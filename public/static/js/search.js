const PAGE_SIZE = 20;
const MY_LIBRARY_INVITE = "내 도서관을 정하면 대출 상태가 먼저 표시돼요";
const SEARCH_PARAMS = new URLSearchParams(window.location.search);
const SEARCH_API_ENDPOINT = "/api/live_search";
// The streamed request may go straight to the search server (see search.html); "" = this site.
const SEARCH_STREAM_ORIGIN = (document.querySelector('meta[name="soulib-search-stream"]') || {}).content || "";
const libraryPreferences = window.SoulibLibraryPreferences;
const PROVIDER_LABELS = {
    "교보": "교보",
    "교보문고": "교보",
    "yes24": "YES24",
    "YES24": "YES24",
    "Bookcube": "기타",
    "북큐브": "기타",
    "FxLibrary": "기타",
    "알라딘": "알라딘",
    "알라딘커뮤니케이션": "알라딘",
    "인터파크": "인터파크",
    "오픈OPMS": "오픈OPMS",
    "Y2Books": "Y2Books",
    "ECO": "ECO",
    "기타": "기타",
    "기타 도서관": "기타",
};

const CARD_SUMMARY_HYDRATE_LIMIT = 5;
const MIN_COVER_SOURCE_WIDTH = 170;

let currentResults = [];
let filteredResults = [];
let renderIndex = 0;
let totalCount = 0;
let currentQueryText = "";
let refineQueryText = "";
let loadMoreInFlight = false;
let searchController = null;
let loadMoreController = null;
let searchGeneration = 0;
let currentMeta = {};
// Next server offset for "더 보기". With an early answer the screen order is
// not the server order, so this counts server items, not cards.
let serverOffset = 0;
// While true, cards come from the early answer and wait for library counts.
let holdingsPending = false;
let lastSuccessParams = "";
let currentFilters = { providers: [], libraries: [] };
let selectedProviders = new Set();
// Library codes chosen in the filter: this search and its address only, never
// remembered. "내 도서관" (saved list) is separate and never narrows a search.
let selectedLibraries = new Set(libraryPreferences ? libraryPreferences.selection(SEARCH_PARAMS) : []);
let librariesExplicit = SEARCH_PARAMS.has("libraries");
let tempMyLibraries = new Set();
// Private mode and the like: no "내 도서관" row at all, no failure notice.
const myLibraryStorable = !!(libraryPreferences && libraryPreferences.storable());
let selectedField = "title_author"; // search field: title+author
let tempSelectedProviders = new Set();
let tempSelectedLibraries = new Set();
let tempSelectedField = "title_author";
const summaryHydrateStarted = new Set();
const filterSummary = document.getElementById("filter-summary");
const searchPageEl = document.querySelector(".search-page");
const searchEmptyState = document.getElementById("search-empty-state");
const shelf = window.SoulibShelf;
const shelfPicker = window.SoulibShelfPicker;
const renderedBooksByShelfKey = new Map();
// 2-5: one line per card from the reader's saved libraries, asked after the search.
const myAvailability = window.SoulibMyAvailability;
const myAvailabilityChecker = myAvailability ? myAvailability.createChecker() : null;
let mySavedLibraries = [];
let myAvailabilityObserver = null;
let myAvailabilityRunning = false;
let myAvailabilityScrollTimer = null;
// Books whose card said a saved library can lend or read it now, per search: sent once.
let myAvailabilityShown = null;
// my_library_available is sent once per search: when the full answer is on screen
// and the first round of 내 도서관 checks (the cards on screen) has answered. Not on leaving.
let myAvailSummary = null;
// 2-7 "대출 가능만": kept in the address (&loan=1) only, never remembered for the next visit.
const loanStatus = window.SoulibLibraryStatus;
let loanOnly = SEARCH_PARAMS.get("loan") === "1";
let loanTotal = null;            // books not confirmed out in the whole stored answer (server count)
let lastPending = [];
let serverPrefixKeys = new Set(); // books from the first serverOffset places of the stored answer
let loanPageKeys = new Set();    // books received from loan=1 pages
const RESULT_BOOKMARK_ICON = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 4h12a1 1 0 0 1 1 1v15l-7-4-7 4V5a1 1 0 0 1 1-1Z"></path></svg>';

function _isValidSearchField(value) {
    return value === "title_author" || value === "title" || value === "author" || value === "publisher";
}

// In "(영등포·성북·성동·송파)은" only the last name, ")" and the particle stay
// together ("송파)은"), so the particle never starts a line alone; a long list
// can still wrap after any "·".
function setFeedbackText(holder, text) {
    const nodes = [];
    String(text || "").split(/(\([^()]*\)[가-힣]?)/).filter(Boolean).forEach((part) => {
        const bracket = part.match(/^\(([^()]*)\)([가-힣]?)$/);
        if (!bracket) {
            nodes.push(document.createTextNode(part));
            return;
        }
        const names = bracket[1].split("·");
        const last = names.pop();
        names.forEach((name, index) => {
            // Each name holds its '·', so a wrapped line never starts with '·' (12-18 QA, 188 screen).
            const piece = document.createElement("span");
            piece.className = "search-feedback-name";
            piece.textContent = `${index ? "" : "("}${name}·`;
            nodes.push(piece);
            nodes.push(document.createElement("wbr"));
        });
        const keep = document.createElement("span");
        keep.className = "search-feedback-keep";
        keep.textContent = `${names.length ? "" : "("}${last})${bracket[2]}`;
        nodes.push(keep);
    });
    holder.replaceChildren(...nodes);
}

function showSearchFeedback(text, options = {}) {
    const feedback = document.getElementById("search-feedback");
    if (!feedback) return;
    setFeedbackText(document.getElementById("search-feedback-text"), text);
    document.getElementById("search-retry").hidden = !options.retry;
    document.getElementById("search-reset-filters").hidden = !options.reset;
    const loanOffButton = document.getElementById("search-loan-off");
    if (loanOffButton) {
        loanOffButton.hidden = !options.loanOff;
        if (options.loanOff) loanOffButton.textContent = `대출 중 ${options.loanOff}권 보기`;
    }
    // Zero results look like the empty search screen: icon, one title line, one hint line.
    // What the reader can still do (다시 검색, 필터 해제) sits under it in a notice box.
    // When too many libraries went unanswered to say "없어요", the same screen says so plainly.
    const zero = document.getElementById("search-zero-state");
    const unsure = options.zero === "unsure";
    if (zero) {
        zero.hidden = !options.zero;
        if (zero.classList) zero.classList.toggle("is-unsure", unsure);
        const title = document.getElementById("search-zero-title");
        if (title) title.textContent = unsure ? "아직 다 찾지 못했어요" : "검색 결과가 없어요";
        const desc = document.getElementById("search-zero-desc");
        if (desc) desc.textContent = unsure ? "잠시 후 다시 검색해보세요." : "제목을 줄이거나 저자로 검색해보세요.";
    }
    const box = document.getElementById("search-feedback-box");
    if (box) {
        box.hidden = !text;
        // One grey mark per note, in the same slot as the 내 도서관 bookmark: retry, filter, or plain note.
        if (box.dataset) box.dataset.icon = options.retry ? "retry" : (options.reset || options.loanOff) ? "filter" : "info";
    }
    feedback.hidden = !text && !options.zero;
}

function hasSearchFilters() {
    return selectedField !== "title_author" || selectedProviders.size > 0 || selectedLibraries.size > 0 || !!refineQueryText;
}

function failedSearchLibraryCount() {
    if (Array.isArray(currentMeta.failed_libraries) && currentMeta.failed_libraries.length) return currentMeta.failed_libraries.length;
    return (Array.isArray(currentMeta.diagnostics) ? currentMeta.diagnostics : []).reduce((count, diagnostic) => {
        const errors = Array.isArray(diagnostic.errors) ? diagnostic.errors.length : 0;
        return count + Math.max(Number(diagnostic.error_count) || 0, errors);
    }, 0);
}

function unavailableLibraryNote() {
    // Libraries the server is temporarily skipping after repeated failures.
    // They are reported by name without a retry button, because retrying now
    // cannot reach them.
    const failed = Array.isArray(currentMeta.failed_libraries) ? currentMeta.failed_libraries : [];
    const unavailable = new Set(Array.isArray(currentMeta.unavailable_libraries) ? currentMeta.unavailable_libraries : []);
    if (!failed.length || !failed.every((code) => unavailable.has(code))) return "";
    const names = Array.isArray(currentMeta.unavailable_library_names) ? currentMeta.unavailable_library_names.filter(Boolean) : [];
    const label = names.length ? names.join("·") : `${unavailable.size}곳`;
    return `현재 연결되지 않는 도서관(${label})은 확인하지 못했어요.`;
}

// Libraries that failed this time, not counting the known-unreachable ones.
function realFailedLibraryCount() {
    const failed = Array.isArray(currentMeta.failed_libraries) ? currentMeta.failed_libraries : [];
    if (!failed.length) return failedSearchLibraryCount();
    const known = new Set(Array.isArray(currentMeta.unavailable_libraries) ? currentMeta.unavailable_libraries : []);
    return failed.filter((code) => !known.has(code)).length;
}

// Libraries that answered with only part of their list (later pages ran out of time, or
// one of title/author failed). Counted like the unchecked note: "종로는 일부 결과만 가져왔어요.",
// "도서관 2곳(종로·강남)은 …", and from four on "도서관 4곳은 …".
// The particle after one name follows its final sound.
function incompleteLibraryNote() {
    const names = (Array.isArray(currentMeta.incomplete_library_names) ? currentMeta.incomplete_library_names : []).filter(Boolean);
    if (!names.length) return "";
    if (names.length >= 4) return `도서관 ${names.length}곳은 일부 결과만 가져왔어요.`;
    if (names.length > 1) return `도서관 ${names.length}곳(${names.join("·")})은 일부 결과만 가져왔어요.`;
    const last = names[0];
    const code = last.charCodeAt(last.length - 1) - 0xac00;
    const topic = code >= 0 && code <= 11171 && code % 28 ? "은" : "는";
    return `${last}${topic} 일부 결과만 가져왔어요.`;
}

// Outcome copy (zero-fail design 2026-12-16, cases 1-7):
// "불러오지 못했습니다" only when no library answered; otherwise say what was
// checked and name what was not. Retry only when a real failure could change.
function showSearchOutcome() {
    if (loanOnly && currentResults.length && !loanVisibleCount() && !(loanTotal > 0)) {
        showLoanZero();
        return;
    }
    const meta = currentMeta || {};
    const searched = Number(meta.searched_libraries) || 0;
    const answered = Number(meta.successful_libraries) || 0;
    const reset = hasSearchFilters();
    const missed = failedSearchLibraryCount();
    if (meta.partial && searched > 0 && answered === 0) {
        if (!currentResults.length) document.getElementById("status").textContent = "";
        showSearchFeedback("검색 결과를 불러오지 못했어요.", {retry: true, zero: currentResults.length ? false : "unsure"});
        return;
    }
    const zero = !currentResults.length;
    // A library that sent only part of its list is said in the same note, after any other sentence.
    const partNote = incompleteLibraryNote();
    const say = (text, options) => showSearchFeedback([text, partNote].filter(Boolean).join(" "),
        partNote ? {...options, retry: true} : options);
    // With filters on and nothing found, the notice box offers to clear them.
    const filterNote = zero && reset ? "필터를 적용한 결과예요." : "";
    if (!meta.partial || !missed) {
        say(filterNote, {reset: !!filterNote, zero});
        return;
    }
    if (!realFailedLibraryCount()) {
        const note = unavailableLibraryNote();
        say(note || filterNote, {reset: zero && reset, zero});
        return;
    }
    const names = [...(meta.failed_library_names || []), ...(meta.unavailable_library_names || [])].filter(Boolean);
    const named = missed <= 4 && names.length === missed && answered > missed;
    const gap = named ? `도서관 ${missed}곳(${names.join("·")})은 확인하지 못했어요.` : `${missed}곳은 확인하지 못했어요.`;
    if (!zero) {
        say(named ? gap : `도서관 ${gap}`, {retry: true});
    } else if (named) {
        say(gap, {retry: true, reset, zero});
    } else {
        // Too many libraries unchecked to say "결과가 없어요": the zero screen says "아직 다 찾지 못했어요".
        document.getElementById("status").textContent = "";
        // Short enough for two lines at 360: the title above already says the search is not complete.
        say(`도서관 ${answered}곳에는 없고, ${missed}곳은 확인하지 못했어요.`, {retry: true, reset, zero: "unsure"});
    }
}

// Famous books no Seoul e-library holds (library team list): one note above the results, which stay
// as they are. Shown from the first answer on; the server drops it once the original turns up.
let notHeldShownId = "";
let notHeldNotice = null;
function renderNotHeld(notice) {
    notHeldNotice = notice || null;
    const box = document.getElementById("not-held-box");
    if (!box) return;
    if (!notice || !notice.text) {
        box.hidden = true;
        return;
    }
    document.getElementById("not-held-text").textContent = notice.text;
    const below = document.getElementById("not-held-below");
    // '요약·해설서나' is one word: the line may break before it, never at its '·'.
    below.replaceChildren(...String(notice.below || "").split(/(\S*·\S*)/).filter(Boolean).map(part => {
        if (!part.includes("·")) return document.createTextNode(part);
        const word = document.createElement("span");
        word.className = "search-feedback-keep";
        word.textContent = part;
        return word;
    }));
    below.hidden = !notice.below;
    const link = document.getElementById("not-held-author");
    const authorLink = notice.author_link;
    link.hidden = !authorLink;
    if (authorLink) {
        link.textContent = `${authorLink.label} ›`;
        link.href = `/search?${new URLSearchParams({q: authorLink.query, field: "author"})}`;
        link.dataset.bookId = notice.id || "";
    }
    document.getElementById("not-held-checked").textContent = notice.checked || "";
    box.hidden = false;
    if (notHeldShownId !== notice.id) {
        notHeldShownId = notice.id;
        trackSearch("not_held_notice_view", {book_id: notice.id});
    }
}
document.getElementById("not-held-author")?.addEventListener("click", event => {
    trackSearch("not_held_author_click", {book_id: event.currentTarget.dataset.bookId || ""});
});

function trackSearch(name, params) {
    if (window.SoulibAnalytics) window.SoulibAnalytics.track(name, params);
}

function providerLabel(raw) {
    if (!raw) return "기타";
    const mapped = PROVIDER_LABELS[raw];
    if (mapped === "교보" || mapped === "YES24") return mapped;
    const value = String(raw).trim().toLowerCase();
    if (value.includes("교보") || value.includes("kyobo")) return "교보";
    if (value.includes("yes24")) return "YES24";
    return "기타";
}

function setSearchEmpty(visible) {
    if (!searchEmptyState) return;
    searchEmptyState.hidden = !visible;
}

function escapeAttr(value) {
    return String(value || "")
        .replaceAll("&", "&amp;")
        .replaceAll('"', "&quot;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;");
}

function escapeHtml(value) {
    return String(value || "")
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#39;");
}

function coverCandidateUrls(book) {
    const urls = [];
    function addUrl(value) {
        const url = String(value || "").trim();
        if (!url || urls.includes(url)) return;
        if (!/^https?:\/\//i.test(url) && !url.startsWith("//")) return;
        urls.push(url.startsWith("//") ? `https:${url}` : url);
    }
    addUrl(book && book.image_url);
    (Array.isArray(book && book.image_candidates) ? book.image_candidates : []).forEach(candidate => {
        addUrl(typeof candidate === "string" ? candidate : candidate && (candidate.url || candidate.image_url));
    });
    return urls;
}

function coverImageHtml(book) {
    const urls = coverCandidateUrls(book);
    if (!urls.length) return `<div class="no-img">이미지 없음</div>`;
    return `<img src="${escapeAttr(urls[0])}" data-cover-candidates="${escapeAttr(JSON.stringify(urls))}" data-cover-index="0" loading="lazy" alt="">`;
}

function nextCoverCandidate(img) {
    let candidates = [];
    try {
        candidates = JSON.parse(img.getAttribute("data-cover-candidates") || "[]");
    } catch (err) {
        candidates = [];
    }
    const current = Number(img.getAttribute("data-cover-index") || 0);
    const next = candidates[current + 1];
    if (!next) return false;
    img.setAttribute("data-cover-index", String(current + 1));
    img.src = next;
    return true;
}

function coverFallback(img) {
    const parent = img.parentElement;
    if (!parent) return;
    parent.innerHTML = `<div class="no-img">이미지 없음</div>`;
}

function bindCoverUpgrades(scope) {
    const root = scope || document;
    root.querySelectorAll("img[data-cover-candidates]:not([data-cover-bound])").forEach(img => {
        img.setAttribute("data-cover-bound", "1");
        img.addEventListener("error", () => {
            if (!nextCoverCandidate(img)) coverFallback(img);
        });
        img.addEventListener("load", () => {
            if (img.naturalWidth > 0 && img.naturalWidth < MIN_COVER_SOURCE_WIDTH) {
                nextCoverCandidate(img);
            }
        });
        if (img.complete && img.naturalWidth > 0 && img.naturalWidth < MIN_COVER_SOURCE_WIDTH) {
            nextCoverCandidate(img);
        } else if (img.complete && img.naturalWidth === 0 && img.getAttribute("src")) {
            // Already failed before this listener existed (a cached 404, or coming back to the page).
            if (!nextCoverCandidate(img)) coverFallback(img);
        }
    });
}

function liveDetailUrlForBook(book) {
    if (book.live_detail_url) return book.live_detail_url;
    if (book.book_id) return "";
    const title = String(book.title || "").trim();
    if (!title) return "";
    const params = new URLSearchParams();
    params.set("title", title);
    params.set("author", String(book.author || "").trim());
    params.set("publisher", String(book.publisher || "").trim());
    return `/live_book?${params.toString()}`;
}

// The cover a card is showing goes with it to the book page, so one book shows one cover on every screen.
function handOffCover(url, img) {
    try {
        if (!url || !img || !img.complete || !(img.naturalWidth > 0)) return;
        const params = new URL(url, window.location.origin).searchParams;
        const id = [params.get("title"), params.get("author"), params.get("publisher")].map(v => String(v || "").trim()).join("|");
        sessionStorage.setItem("soulib.coverHandoff", JSON.stringify({id, src: img.currentSrc || img.src}));
    } catch (err) { /* private mode: the book page picks its own cover */ }
}

function navigateToDetail(url) {
    if (!url) return;
    saveSearchReturn();
    window.location.href = url;
}

function fallbackShelfKey(book) {
    const clean = value => String(value || "").trim().toLowerCase().replace(/[\s\[\]\(\){}<>.,/|\\\-_:;"'`~!?]/g, "");
    const title = clean(book && book.title);
    if (!title) return "";
    const author = clean(book && book.author);
    const publisher = clean(book && book.publisher);
    const secondary = author || publisher;
    return secondary ? `meta:${title}|${secondary}` : `meta:${title}`;
}

function shelfButtonHtml(book) {
    const key = shelf ? shelf.keyFor(book) : fallbackShelfKey(book);
    if (!key) return "";
    renderedBooksByShelfKey.set(key, book);
    const title = String(book.title || "도서");
    return `
        <button class="result-shelf-btn js-shelf-add"
                type="button"
                data-shelf-key="${escapeAttr(key)}"
                aria-label="${escapeAttr(`${title} 내 서재에 담기`)}"
                title="내 서재에 담기">${RESULT_BOOKMARK_ICON}</button>
    `;
}

function syncShelfButtons() {
    if (!shelf || !shelfPicker) return;
    document.querySelectorAll(".js-shelf-add[data-shelf-key]").forEach(button => {
        const key = button.getAttribute("data-shelf-key");
        const book = renderedBooksByShelfKey.get(key);
        if (book) shelfPicker.syncTrigger(button, book);
    });
}

function extractLibraries(book) {
    if (Array.isArray(book.libraries)) return book.libraries;
    const libField = book.library;
    if (!libField) return [];
    if (typeof libField === "object") {
        const arr = [];
        Object.values(libField).forEach(v => {
            if (Array.isArray(v)) {
                v.forEach(name => arr.push({ short: name, name, homepage_url: LIB_URLS[name] || "#" }));
            }
        });
        return arr;
    }
    return [{ short: String(libField), name: String(libField), homepage_url: LIB_URLS[libField] || "#" }];
}

function buildFilters(results, filters) {
    const providerSet = new Set();
    const libSet = new Set();
    if (filters && Array.isArray(filters.providers)) {
        filters.providers.forEach(p => providerSet.add(providerLabel(p)));
    } else {
        results.forEach(r => {
            if (r.provider) providerSet.add(providerLabel(r.provider));
        });
    }
    if (filters && Array.isArray(filters.libraries)) {
        filters.libraries.forEach(l => libSet.add(l));
    } else {
        results.forEach(r => {
            extractLibraries(r).forEach(l => libSet.add(l.short || l.name));
        });
    }
    currentFilters = {
        providers: [...providerSet].sort(),
        libraries: [...libSet].sort(),
    };
}


function resetFilters() {
    selectedField = "title_author";
    selectedProviders.clear();
    selectedLibraries.clear();
    librariesExplicit = true;
    refineQueryText = "";
    if (refineToggle) refineToggle.checked = false;
    if (searchTopInput) {
        searchTopInput.value = currentQueryText;
        searchTopInput.placeholder = "검색어를 입력하세요";
    }
    updateFilterSummary();
    updateLibraryScope();
    if (currentQueryText) fetchSearch(currentQueryText, "");
}

function applyFilters(reset = true) {
    filteredResults = currentResults.slice();
    if (searchPageEl) {
        searchPageEl.classList.toggle("has-results", filteredResults.length > 0);
    }
    if (reset) {
        renderIndex = 0;
        document.getElementById('results').innerHTML = "";
    }
    const countText = totalCount ? totalCount.toLocaleString() : filteredResults.length.toLocaleString();
    document.getElementById('status').innerText = loanOnly ? loanStatusText() : `${searchStatusLabel()}검색 결과 ${countText}권`;
    updateFilterSummary();

    const loadMoreBtn = document.getElementById('load-more');
    if (filteredResults.length === 0) {
        if (loadMoreBtn) loadMoreBtn.style.display = "none";
        showSearchOutcome();
        return;
    }

    renderMore();
}

function searchStatusLabel() {
    const prefix = currentQueryText ? `'${currentQueryText}'` : "";
    const refineLabel = refineQueryText ? ` + '${refineQueryText}'` : "";
    return prefix ? `${prefix}${refineLabel} ` : "";
}

function bookKey(book) {
    return (book && (book.group_key || book.live_detail_key)) || fallbackShelfKey(book);
}

function skeletonCardsHtml(count) {
    const card = '<div class="card card-skeleton" aria-hidden="true"><div class="thumb-wrap"><div class="thumb"></div></div>'
        + '<div class="info"><div class="skeleton-bar is-title"></div><div class="skeleton-bar is-author"></div><div class="skeleton-bar is-publisher"></div></div></div>';
    return card.repeat(count);
}

// Reads the newline-delimited answer of ?stream=1: an optional early line and
// progress lines, then the final line (the regular response). Resolves with the final line.
async function readSearchLines(response, onEarly) {
    let finalLine = null;
    const handle = text => {
        if (!text.trim()) return;
        const line = JSON.parse(text);
        if (line.stage === "early" || line.stage === "progress") onEarly(line);
        else if (line.stage === "final") finalLine = line;
    };
    if (response.body && typeof response.body.getReader === "function" && typeof TextDecoder === "function") {
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        for (;;) {
            const {done, value} = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, {stream: true});
            let newline;
            while ((newline = buffer.indexOf("\n")) >= 0) {
                handle(buffer.slice(0, newline));
                buffer = buffer.slice(newline + 1);
            }
        }
        handle(buffer + decoder.decode());
    } else {
        (await response.text()).split("\n").forEach(handle);
    }
    return finalLine;
}

// One search request. Tries the streamed answer first; if that breaks before
// the final line, asks once more for the regular single answer.
async function requestSearch(params, signal, onEarly) {
    try {
        const response = await fetch(`${SEARCH_STREAM_ORIGIN}${SEARCH_API_ENDPOINT}?${params}&stream=1`, {signal});
        if (!response.ok) throw new Error("http");
        const finalLine = await readSearchLines(response, onEarly);
        if (finalLine) return finalLine;
        throw new Error("stream_incomplete");
    } catch (error) {
        if (error.name === "AbortError") throw error;
        const response = await fetch(`${SEARCH_API_ENDPOINT}?${params}`, {signal});
        if (!response.ok) throw new Error("http");
        return response.json();
    }
}

function showEarlyResults(page) {
    const items = Array.isArray(page.items) ? page.items : [];
    if (!items.length) return false;
    const resultsDiv = document.getElementById('results');
    resultsDiv.replaceChildren();
    renderIndex = 0;
    renderedBooksByShelfKey.clear();
    currentResults = items.slice();
    filteredResults = items.slice();
    totalCount = 0;
    holdingsPending = true;
    if (searchPageEl) searchPageEl.classList.add("has-results");
    document.getElementById('loading-spinner').style.display = "none";
    showPendingLibraries(page.pending);
    renderMore();
    document.getElementById('load-more').style.display = "none";
    return true;
}

// "도서관 3곳 확인 중" while many libraries are still answering, their names
// once only one or two are left ("강남 확인 중", "강남·종로 확인 중").
function pendingLibrariesText(pending) {
    // One place per district: 서대문 owned and subscription still answering read "서대문", counted once.
    const places = [...new Set((Array.isArray(pending) ? pending : []).map(lib => lib.short || lib.name || lib.code).filter(Boolean))];
    if (!places.length) return "확인 중";
    if (places.length > 2) return `도서관 ${places.length}곳 확인 중`;
    return `${places.join("·")} 확인 중`;
}

function showPendingLibraries(pending) {
    lastPending = pending;
    // Screen readers hear the result line once, when the full answer is in.
    const head = loanOnly ? `${loanStatusText()} ` : `${searchStatusLabel()}검색 결과 `;
    document.getElementById('status').innerHTML = `<span aria-hidden="true">${escapeHtml(head)}<span class="more-pending"><span class="more-pending-dot"></span>${escapeHtml(pendingLibrariesText(pending))}</span></span>`;
}

// A later progress line: placed cards stay where they are (their data and face
// are refreshed), new books join at the bottom of the first page, nothing is
// removed. Two cards that turn out to be one book are merged at the end.
function addProgressResults(page) {
    const items = Array.isArray(page.items) ? page.items : [];
    const byKey = new Map();
    items.forEach(book => {
        byKey.set(bookKey(book), book);
        (book.group_aliases || []).forEach(alias => { if (!byKey.has(alias)) byKey.set(alias, book); });
    });
    const used = new Set();
    currentResults = currentResults.map(book => {
        const fresh = byKey.get(bookKey(book));
        if (!fresh || used.has(fresh)) return book;
        used.add(fresh);
        return {...fresh, group_key: bookKey(book), live_detail_key: book.live_detail_key || fresh.live_detail_key};
    });
    filteredResults = currentResults.slice();
    const placedKeys = new Set(currentResults.map(bookKey));
    const added = items.filter(book => !used.has(book) && !placedKeys.has(bookKey(book))
        && !(book.group_aliases || []).some(alias => placedKeys.has(alias)));
    const room = Math.max(0, PAGE_SIZE - currentResults.length);
    if (room > 0 && added.length) {
        const fitting = added.slice(0, room);
        currentResults = currentResults.concat(fitting);
        filteredResults = currentResults.slice();
        renderMore({limit: fitting.length, isNew: true});
    }
    // Placed cards keep their place; their face follows the data at once: the third line, and when
    // more libraries make another edition the representative, its title, publisher, cover and link
    // together, so the card never shows one edition's name on another's cover or link.
    const books = booksByCardKey();
    document.getElementById("results").querySelectorAll(".js-book-card[data-group-key]").forEach(card => {
        const book = books.get(card.dataset.groupKey);
        if (!book) return;
        fillCardFromFinal(card, book);
        const shelfButton = card.querySelector(".js-shelf-add");
        if (shelfButton) renderedBooksByShelfKey.set(shelfButton.getAttribute("data-shelf-key"), book);
    });
    keepLoanCardsInPlace();
    showPendingLibraries(page.pending);
}

// 2-3b: the saved libraries have all answered (none is still pending), so
// their copies of each book on screen are known and its line can be asked now.
function savedLibrariesAnswered(pending) {
    const list = Array.isArray(pending) ? pending : [];
    return !list.some(lib => mySavedLibraries.some(saved => (saved.code && saved.code === lib.code)
        || (saved.name && (saved.name === lib.short || saved.name === lib.name))));
}

function fillCardFromFinal(card, book) {
    // The final answer settles the card's representative edition: its title and publisher replace the
    // early answer's, with the cover below, so the card never shows one edition's name on another's data.
    const title = String(book.title || "");
    const titleLine = card.querySelector(".title");
    if (titleLine && title && titleLine.textContent !== title) {
        titleLine.textContent = title;
        titleLine.setAttribute("title", title);
        const oldBase = card.dataset.ariaBase || "";
        const newBase = `${title} 상세로 이동`;
        card.dataset.ariaBase = newBase;
        const label = card.getAttribute("aria-label") || "";
        if (oldBase && label.startsWith(oldBase)) card.setAttribute("aria-label", newBase + label.slice(oldBase.length));
    }
    const byline = card.querySelector(".meta-byline");
    const publisher = String(book.publisher || "");
    let publisherLine = card.querySelector(".meta-publisher");
    if (byline && publisher) {
        if (!publisherLine) {
            publisherLine = document.createElement("span");
            publisherLine.className = "meta-publisher";
            byline.append(publisherLine);
        }
        const text = `${book.author || byline.querySelector(".meta-author")?.textContent ? " · " : ""}${publisher}`;
        if (publisherLine.textContent !== text) publisherLine.textContent = text;
    } else if (publisherLine && !publisher) publisherLine.remove();
    updateAvailLine(card, book);
    // A coauthor card merged into another shows the book's main author, as the detail page does.
    const authorLine = card.querySelector(".meta-author");
    if (authorLine && book.author && authorLine.textContent !== String(book.author)) authorLine.textContent = String(book.author);
    const detailUrl = liveDetailUrlForBook(book);
    if (detailUrl) card.dataset.liveDetailUrl = detailUrl;
    const placed = renderedBooksByShelfKey.get(card.querySelector(".js-shelf-add")?.getAttribute("data-shelf-key"));
    if (placed && (book.image_url || "") !== (placed.image_url || "")) {
        const thumb = card.querySelector(".thumb");
        if (thumb) {
            thumb.innerHTML = coverImageHtml(book);
            // The new cover gets the same next-address and '이미지 없음' handling as the first one.
            bindCoverUpgrades(thumb);
        }
    }
}

// Puts the full answer under an early one: placed cards keep their order and
// get counts, cover and detail link; new books join at the end.
function mergeFinalIntoEarly(data) {
    const finalItems = Array.isArray(data.items) ? data.items : [];
    const byKey = new Map(finalItems.map(book => [bookKey(book), book]));
    // A book shown early under a coauthor's key may arrive merged under another key.
    finalItems.forEach(book => (book.group_aliases || []).forEach(alias => { if (!byKey.has(alias)) byKey.set(alias, book); }));
    const resultsDiv = document.getElementById('results');
    const cards = new Map([...resultsDiv.querySelectorAll(".js-book-card[data-group-key]")]
        .map(card => [card.dataset.groupKey, card]));
    holdingsPending = false; // before the cards are filled, or their line would keep the "still asking" words
    const placedKeys = new Set();
    const placedFinal = new Set();
    const placed = currentResults.map(book => {
        const key = bookKey(book);
        placedKeys.add(key);
        const finalBook = byKey.get(key);
        const card = cards.get(key);
        if (finalBook && placedFinal.has(finalBook)) {
            // Two early cards turned out to be one book: keep the first.
            if (card) card.remove();
            return null;
        }
        if (finalBook) {
            placedFinal.add(finalBook);
            placedKeys.add(bookKey(finalBook));
        }
        if (card && finalBook) {
            card.dataset.groupKey = bookKey(finalBook);
            fillCardFromFinal(card, finalBook);
        }
        else if (card) updateAvailLine(card, book);
        if (finalBook) {
            const shelfButton = card && card.querySelector(".js-shelf-add");
            if (shelfButton) renderedBooksByShelfKey.set(shelfButton.getAttribute("data-shelf-key"), finalBook);
        }
        return finalBook || book;
    }).filter(Boolean);
    const added = finalItems.filter(book => !placedKeys.has(bookKey(book)));
    currentResults = placed.concat(added);
    filteredResults = currentResults.slice();
    renderIndex = placed.length;
    // Late books fill the first page only; the rest wait behind "더 보기".
    const room = Math.max(0, PAGE_SIZE - placed.length);
    if (room > 0 && added.length) renderMore({limit: room, isNew: true});
    keepLoanCardsInPlace();
}

async function fetchSearch(query, refine, {resume = false} = {}) {
    const retryButton = document.getElementById("search-retry");
    let restoreRetryFocus = document.activeElement === retryButton;
    if (searchController) searchController.abort();
    if (loadMoreController) loadMoreController.abort();
    loadMoreInFlight = false;
    setLoadMoreLoading(false);
    const generation = ++searchGeneration;
    stopMyAvailability();
    myAvailSummary = {done: false, seen: false, pending: 0, sent: false};
    mySavedLibraries = libraryPreferences ? libraryPreferences.read() : [];
    const controller = new AbortController();
    searchController = controller;
    const started = performance.now();
    const statusDiv = document.getElementById('status');
    const resultsDiv = document.getElementById('results');
    const loader = document.getElementById('loading-spinner');
    const loadMoreBtn = document.getElementById('load-more');
    const params = new URLSearchParams({query, field: selectedField, limit: String(PAGE_SIZE), offset: "0"});
    const searchMetrics = {search_term: [query, refine].filter(Boolean).join(" ").slice(0, 200), field: selectedField,
        provider_count: selectedProviders.size, library_count: selectedLibraries.size};
    if (refine) params.set("refine", refine);
    if (selectedProviders.size) params.set("providers", [...selectedProviders].join(","));
    if (selectedLibraries.size) params.set("libraries", [...selectedLibraries].join(","));
    const keepResults = params.toString() === lastSuccessParams && currentResults.length > 0;
    setSearchEmpty(false);
    showSearchFeedback("");
    if (!keepResults && !resume) {
        notHeldShownId = "";
        renderNotHeld(null);
        if (searchPageEl) searchPageEl.classList.remove("has-results");
        resultsDiv.replaceChildren();
        renderIndex = 0;
        currentResults = [];
        filteredResults = [];
        totalCount = 0;
        renderedBooksByShelfKey.clear();
        summaryHydrateStarted.clear();
        resultsDiv.innerHTML = skeletonCardsHtml(3);
        if (window.scrollY > 0) window.scrollTo({top: 0, behavior: "instant"}); // a new list starts at its first book
    }
    // resume: the reader left before every library had answered. The cards that came back stay
    // where they are, as after an early answer, and this answer fills them in.
    holdingsPending = resume;
    loanTotal = null;
    let earlyShownAt = resume ? started : 0;
    let fillLoanAfter = false;
    if (resume) showPendingLibraries(lastPending);
    else statusDiv.textContent = "검색 중…";
    resultsDiv.setAttribute("aria-busy", "true");
    loader.style.display = "none";
    loadMoreBtn.style.display = "none";
    syncSearchPageUrl(query, refine);
    if (!resume) trackSearch("search_start", searchMetrics);
    try {
        const data = await requestSearch(params, controller.signal, page => {
            if (generation !== searchGeneration || keepResults) return;
            renderNotHeld(page.not_held);
            if (earlyShownAt) addProgressResults(page);
            else if (showEarlyResults(page)) earlyShownAt = performance.now();
            else return;
            if (savedLibrariesAnswered(page.pending)) startMyAvailability();
        });
        if (generation !== searchGeneration) return;
        if (data.error) throw new Error("api");
        renderNotHeld(data.not_held);
        const items = Array.isArray(data.items) ? data.items : [];
        const pageSize = Number(data.page_size);
        serverOffset = Number.isFinite(pageSize) ? pageSize : items.length;
        currentMeta = data.meta || {};
        lastSuccessParams = params.toString();
        noteServerPage(data, items, false, true);
        const totalValue = Number(data.total);
        if (earlyShownAt) {
            mergeFinalIntoEarly(data);
            totalCount = Number.isFinite(totalValue) ? totalValue : currentResults.length;
            buildFilters(currentResults, data.filters || null);
            statusDiv.innerText = loanOnly ? loanStatusText() : `${searchStatusLabel()}검색 결과 ${(totalCount || currentResults.length).toLocaleString()}권`;
            updateFilterSummary();
            renderMoreButton();
        } else {
            currentResults = items;
            totalCount = Number.isFinite(totalValue) ? totalValue : currentResults.length;
            buildFilters(currentResults, data.filters || null);
            applyFilters();
        }
        fillLoanAfter = loanOnly;
        showSearchOutcome();
        loadMoreBtn.onclick = loadMoreFromServer;
        startMyAvailability();
        const finishedAt = performance.now();
        const failedLibraries = currentMeta.failed_libraries;
        // A resumed search is not a new one, and its times would not say how long a search takes.
        if (!resume) trackSearch("search_result", {...searchMetrics, result_count: totalCount, duration_ms: finishedAt - started,
            first_result_ms: (earlyShownAt || finishedAt) - started, streamed: !!earlyShownAt,
            partial: !!currentMeta.partial, failed_library_count: Array.isArray(failedLibraries) ? failedLibraries.length : Number(failedLibraries || 0),
            real_failed_library_count: currentMeta.partial ? realFailedLibraryCount() : 0});
        // Full answer in: my_library_available may go as soon as the first round has answered.
        myAvailSummary.done = true;
        sendMyAvailabilitySummary();
    } catch (error) {
        if (error.name === "AbortError" || generation !== searchGeneration) {
            restoreRetryFocus = false;
            return;
        }
        statusDiv.textContent = "";
        if (holdingsPending) {
            // The early cards stay, but nothing claims they are complete.
            holdingsPending = false;
            // Their counts were only partial: the third line is left empty (its place stays).
            resultsDiv.querySelectorAll(".js-book-card").forEach(card => { if (!card.dataset.myAvailKind) setAvailLine(card, "", false); });
        } else if (!currentResults.length) {
            resultsDiv.replaceChildren();
        }
        showSearchFeedback("검색 결과를 불러오지 못했어요.", {retry: true});
        const errorType = error.name === "TypeError" ? "network" : error.name === "SyntaxError" ? "invalid_response" : error.message;
        trackSearch("search_error", {...searchMetrics, duration_ms: performance.now() - started, error_type: errorType});
    } finally {
        if (generation === searchGeneration) {
            loader.style.display = "none";
            resultsDiv.removeAttribute("aria-busy");
            searchController = null;
            if (restoreRetryFocus && !controller.signal.aborted && document.activeElement === document.body) {
                const focusTarget = !retryButton.hidden ? retryButton : document.getElementById("query");
                if (focusTarget && !focusTarget.closest("[hidden], [inert]") && focusTarget.getClientRects().length) {
                    focusTarget.focus({preventScroll: true});
                }
            }
            if (fillLoanAfter) fillLoanPage();
        }
    }
}

function syncSearchPageUrl(query, refine) {
    if (!window.history || typeof window.history.replaceState !== "function") return;
    const cleanQuery = String(query || "").trim();
    const params = new URLSearchParams();
    if (cleanQuery) params.set("q", cleanQuery);
    if (selectedField && selectedField !== "title_author") params.set("field", selectedField);
    if (refine) params.set("refine", refine);
    if (selectedProviders.size > 0) params.set("providers", [...selectedProviders].join(","));
    if (selectedLibraries.size > 0 || librariesExplicit) params.set("libraries", [...selectedLibraries].join(","));
    if (loanOnly) params.set("loan", "1");
    const nextUrl = params.toString() ? `/search?${params.toString()}` : "/search";
    window.history.replaceState({}, "", nextUrl); // a new list: the place kept for the old one no longer applies
    if (window.SoulibPageLoading && typeof window.SoulibPageLoading.syncReportLinks === "function") {
        window.SoulibPageLoading.syncReportLinks();
    }
}

function search() {
    const query = document.getElementById('query').value.trim();
    if (!query) return alert("검색어를 입력해주세요.");
    currentQueryText = query;
    refineQueryText = "";
    fetchSearch(query, "");
}


function renderMore(options = {}) {
    const resultsDiv = document.getElementById('results');
    const loadMoreBtn = document.getElementById('load-more');
    // With "대출 가능만" on, a page is PAGE_SIZE visible books; loaned ones are
    // placed hidden so turning it off brings them back in their places.
    const span = options.limit || loanRenderSpan(options.visible || PAGE_SIZE);
    const slice = filteredResults.slice(renderIndex, renderIndex + span);
    resultsDiv.querySelectorAll(".card-skeleton").forEach(card => card.remove());
    if (slice.length === 0) {
        if (loadMoreBtn) {
            setLoadMoreLoading(false);
            loadMoreBtn.style.display = "none";
        }
        return;
    }

    slice.forEach(book => {
        const bookId = book.book_id || "";
        const liveDetailUrl = liveDetailUrlForBook(book);
        const title = String(book.title || "");
        const author = String(book.author || "");
        const publisher = String(book.publisher || "");
        const ariaLabel = `${title || "도서"} 상세로 이동`;
        const imgHtml = coverImageHtml(book);
        const availText = holdingsLabel(book);
        const groupKey = bookKey(book);
        const loanHidden = loanHides(book);
        const cardLabel = availText ? `${ariaLabel}, ${availText}` : ariaLabel;

    const html = `
        <div class="card js-book-card${options.isNew ? " is-new" : ""}"${loanHidden ? " hidden data-loan-hidden" : ""} role="link" tabindex="0" aria-label="${escapeAttr(cardLabel)}" data-aria-base="${escapeAttr(ariaLabel)}" ${groupKey ? `data-group-key="${escapeAttr(groupKey)}"` : ""} ${bookId ? `data-book-id="${bookId}"` : ""} ${liveDetailUrl ? `data-live-detail-url="${escapeAttr(liveDetailUrl)}"` : ""} ${book.summary_url ? `data-summary-url="${escapeAttr(book.summary_url)}"` : ""}>
            <div class="thumb-wrap">
                <div class="thumb">${imgHtml}</div>
            </div>
            <div class="info">
                <h3 class="title" title="${escapeAttr(title)}">${escapeHtml(title)}</h3>
                <div class="meta">
                    <div class="meta-byline"><span class="meta-author">${escapeHtml(author)}</span>${publisher ? `<span class="meta-publisher">${author ? " · " : ""}${escapeHtml(publisher)}</span>` : ""}</div>
                    <div class="meta-avail" data-my-avail>${availText ? `<span class="meta-avail-text">${escapeHtml(availText)}</span>` : ""}</div>
                </div>
            </div>
            ${shelfButtonHtml(book)}
        </div>
    `;
        resultsDiv.insertAdjacentHTML('beforeend', html);
    });
    bindCoverUpgrades(resultsDiv);
    syncShelfButtons();
    hydrateSearchCardSummaries();
    observeMyAvailability(resultsDiv);
    renderIndex += slice.length;
    renderMoreButton();
}

function myAvailabilityEnabled() {
    return !!myAvailabilityChecker && mySavedLibraries.length > 0 && typeof IntersectionObserver === "function";
}

function savedLibraryCount() {
    return myAvailability ? myAvailability.savedLibraryCount(mySavedLibraries) : 0;
}

// One event per search: how many cards of the first round said "대출 가능" / "바로 읽기".
// Waits for the full answer, the first look at the screen and every check it asked.
function sendMyAvailabilitySummary() {
    const state = myAvailSummary;
    if (!state || state.sent || !state.done || !state.seen || state.pending > 0 || !myAvailabilityShown) return;
    state.sent = true;
    const kinds = Array.from(myAvailabilityShown.values());
    trackSearch("my_library_available", {
        available_count: kinds.length,
        loan_count: kinds.filter(kind => kind === "loan").length,
        read_count: kinds.filter(kind => kind === "read").length,
        library_count: savedLibraryCount(),
    });
}

function stopMyAvailability() {
    // Checks still out are dropped with the checker below; a restart counts again.
    if (myAvailSummary) {
        myAvailSummary.pending = 0;
        myAvailSummary.seen = false;
    }
    myAvailabilityRunning = false;
    if (myAvailabilityObserver) myAvailabilityObserver.disconnect();
    myAvailabilityObserver = null;
    window.removeEventListener("scroll", onMyAvailabilityScroll);
    clearTimeout(myAvailabilityScrollTimer);
    myAvailabilityScrollTimer = null;
    if (myAvailabilityChecker) myAvailabilityChecker.reset();
}

// Starts once the full answer is on screen; asks only for cards that come into view.
function startMyAvailability() {
    if (!myAvailabilityEnabled()) return;
    if (myAvailabilityRunning) {
        // Started early (2-3b): the full answer can merge cards and add a
        // saved library's copy to a book already asked; ask those again.
        recheckMyAvailability();
        return;
    }
    myAvailabilityRunning = true;
    myAvailabilityShown = new Map();
    myAvailabilityObserver = new IntersectionObserver(entries => {
        entries.forEach(entry => {
            if (!entry.isIntersecting) return;
            myAvailabilityObserver.unobserve(entry.target);
            askMyAvailability(entry.target);
        });
        // The first report covers every card on screen: that is the first round.
        if (myAvailSummary) myAvailSummary.seen = true;
        sendMyAvailabilitySummary();
    });
    observeMyAvailability(document.getElementById("results"));
    window.addEventListener("scroll", onMyAvailabilityScroll, {passive: true});
}

// A fast scroll can carry a card past the screen between two checks, so the
// observer never sees it. Shortly after scrolling, ask the cards that were
// passed or are on screen and still waiting; each card is asked only once.
function onMyAvailabilityScroll() {
    if (myAvailabilityScrollTimer) return;
    myAvailabilityScrollTimer = setTimeout(() => {
        myAvailabilityScrollTimer = null;
        askPassedMyAvailability();
    }, 250);
}

function askPassedMyAvailability() {
    if (!myAvailabilityRunning || !myAvailabilityObserver) return;
    const viewBottom = window.innerHeight || document.documentElement.clientHeight;
    const waiting = [];
    document.querySelectorAll('#results .js-book-card[data-my-avail-asked="1"]:not([data-my-avail-sent])').forEach(card => {
        const rect = card.getBoundingClientRect();
        if (rect.height > 0 && rect.top < viewBottom) waiting.push({card, onScreen: rect.bottom > 0, top: rect.top});
    });
    // Cards on screen first, then the passed ones nearest the screen.
    waiting.sort((a, b) => (b.onScreen - a.onScreen) || (b.top - a.top));
    waiting.forEach(({card}) => {
        myAvailabilityObserver.unobserve(card);
        askMyAvailability(card);
    });
}

function observeMyAvailability(scope) {
    if (!myAvailabilityRunning || !myAvailabilityObserver || !scope) return;
    let added = false;
    scope.querySelectorAll(".js-book-card[data-group-key]").forEach(card => {
        if (card.dataset.myAvailAsked || !card.querySelector("[data-my-avail]")) return;
        card.dataset.myAvailAsked = "1";
        myAvailabilityObserver.observe(card);
        added = true;
    });
    // The reader may already be past these cards (scrolled down before the
    // search finished, or a filter redrew the list under them): sweep once.
    if (added) onMyAvailabilityScroll();
}

function askMyAvailability(card) {
    if (card.dataset.myAvailSent) return;
    card.dataset.myAvailSent = "1";
    const key = card.dataset.groupKey;
    const book = currentResults.find(item => bookKey(item) === key);
    if (!book) return;
    card.dataset.myAvailHoldings = savedHoldingsSignature(book);
    const state = myAvailSummary && !myAvailSummary.sent ? myAvailSummary : null;
    if (state) state.pending += 1;
    myAvailabilityChecker.check(book, mySavedLibraries, result => {
        showMyAvailability(card, result);
        if (state && state === myAvailSummary && state.pending > 0) {
            state.pending -= 1;
            sendMyAvailabilitySummary();
        }
    });
}

function savedHoldingsSignature(book) {
    return myAvailability.savedHoldings(book, mySavedLibraries).map(lib => lib.code || lib.short || lib.name || "").join(",");
}

function recheckMyAvailability() {
    document.querySelectorAll('#results .js-book-card[data-my-avail-sent]').forEach(card => {
        const book = currentResults.find(item => bookKey(item) === card.dataset.groupKey);
        if (!book || savedHoldingsSignature(book) === card.dataset.myAvailHoldings) return;
        delete card.dataset.myAvailSent;
        askMyAvailability(card);
    });
}

// The card's third line: one text only, the words change in place (the card never moves).
// Green only when a saved library can lend or read it now; everything else grey.
function setAvailLine(card, text, ok) {
    const line = card.querySelector("[data-my-avail]");
    if (!line) return;
    const current = line.querySelector(".meta-avail-text");
    if ((current ? current.textContent : "") === text && line.classList.contains("is-ok") === !!ok) return;
    if (text) {
        const span = document.createElement("span");
        span.className = "meta-avail-text is-fresh";
        span.textContent = text;
        line.replaceChildren(span);
    } else line.replaceChildren();
    line.classList.toggle("is-ok", !!ok);
    const base = card.dataset.ariaBase || "";
    if (base) card.setAttribute("aria-label", text ? `${base}, ${text}` : base);
}

// Numbers from the search answer, unless a saved library's answer is shown.
function updateAvailLine(card, book) {
    if (!book || card.dataset.myAvailKind) return;
    setAvailLine(card, holdingsLabel(book), false);
}

function showMyAvailability(card, result) {
    if (!card.querySelector("[data-my-avail]")) return;
    if (!result) {
        // Asked again and no longer certain: back to the numbers.
        if (card.dataset.myAvailKind) {
            delete card.dataset.myAvailKind;
            if (myAvailabilityShown) myAvailabilityShown.delete(card.dataset.groupKey);
            updateAvailLine(card, booksByCardKey().get(card.dataset.groupKey));
        }
        return;
    }
    card.dataset.myAvailKind = result.kind;
    setAvailLine(card, result.text, result.kind !== "wait");
    if (result.kind !== "wait" && myAvailabilityShown) myAvailabilityShown.set(card.dataset.groupKey, result.kind);
}

// 내 도서관 changed (this page's sheet, a guide page, another tab): ask the
// cards on screen again for the new list, without searching again.
function restartMyAvailability() {
    stopMyAvailability();
    mySavedLibraries = libraryPreferences ? libraryPreferences.read() : [];
    const books = booksByCardKey();
    document.querySelectorAll("#results .js-book-card[data-group-key]").forEach(card => {
        delete card.dataset.myAvailAsked;
        delete card.dataset.myAvailSent;
        delete card.dataset.myAvailHoldings;
        delete card.dataset.myAvailKind;
        updateAvailLine(card, books.get(card.dataset.groupKey));
    });
    if (currentResults.length && !searchController && !holdingsPending) startMyAvailability();
}

// ---- Coming back to the list (book page closed, browser back).
// The list, how far it was opened and the place on it are kept in this tab, tied to this one history
// entry, so nothing is searched again and a new search never inherits an old place. The browser's own
// memory of the page is a bonus only: it drops this page often.
const RETURN_KEY = "soulib.searchReturn";
const RETURN_KEEP = 3;                    // search -> book -> another search -> book -> back, back, back
const RETURN_MAX_AGE_MS = 30 * 60 * 1000; // older loan states are not worth showing: search again

function readSearchReturns() {
    try {
        const saved = JSON.parse(sessionStorage.getItem(RETURN_KEY) || "[]");
        return Array.isArray(saved) ? saved.filter(entry => entry && entry.id) : [];
    } catch (err) {
        return [];
    }
}

function savedLibrarySignature() {
    return mySavedLibraries.map(lib => lib.code || lib.name || "").sort().join(",");
}

function saveSearchReturn() {
    if (!currentQueryText || !currentResults.length || !renderIndex) return;
    try {
        const state = window.history.state || {};
        const id = state.soulibSearch || `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
        if (!state.soulibSearch) window.history.replaceState({...state, soulibSearch: id}, "");
        const cards = [...document.querySelectorAll("#results .js-book-card[data-group-key]")];
        const lead = cards.find(card => !card.hidden && card.getBoundingClientRect().bottom > 0);
        const entry = {
            id, at: Date.now(), query: currentQueryText, refine: refineQueryText,
            refining: isRefineMode(), input: searchTopInput ? searchTopInput.value : "",
            unfinished: !!searchController || holdingsPending, pending: lastPending,
            results: currentResults, shown: renderIndex, total: totalCount, offset: serverOffset,
            meta: currentMeta, filters: currentFilters, params: lastSuccessParams, notHeld: notHeldNotice,
            loanTotal, prefixKeys: [...serverPrefixKeys], loanKeys: [...loanPageKeys],
            libraries: savedLibrarySignature(),
            cards: cards.map(card => ({key: card.dataset.groupKey, kind: card.dataset.myAvailKind || "",
                holdings: card.dataset.myAvailHoldings || "",
                text: card.dataset.myAvailKind ? card.querySelector(".meta-avail-text")?.textContent || "" : ""})),
            // The first card on screen and where its top edge was; the page may be a little taller next time.
            place: window.scrollY > 0 && lead ? {key: lead.dataset.groupKey, top: lead.getBoundingClientRect().top} : null,
        };
        const others = readSearchReturns().filter(item => item.id !== id);
        for (let keep = RETURN_KEEP - 1; keep >= 0; keep -= 1) {
            try {
                sessionStorage.setItem(RETURN_KEY, JSON.stringify([entry, ...others.slice(0, keep)]));
                return;
            } catch (err) { /* storage full: keep fewer */ }
        }
    } catch (err) { /* private mode: coming back searches again, as before */ }
}

function findSearchReturn() {
    // Only back and forward: a reload or a new visit asks the libraries afresh.
    const id = window.history && window.history.state && window.history.state.soulibSearch;
    if (!id) return null;
    const visit = window.performance.getEntriesByType("navigation")[0];
    if (!visit || visit.type !== "back_forward") return null;
    const entry = readSearchReturns().find(item => item.id === id);
    if (!entry || entry.query !== currentQueryText || entry.refine !== refineQueryText) return null;
    if (!Array.isArray(entry.results) || !entry.results.length || !(entry.shown > 0)) return null;
    return Date.now() - entry.at > RETURN_MAX_AGE_MS ? null : entry;
}

function restoreSearchReturn() {
    const entry = findSearchReturn();
    if (!entry) return false;
    mySavedLibraries = libraryPreferences ? libraryPreferences.read() : [];
    myAvailSummary = {done: true, seen: true, pending: 0, sent: true}; // already counted before leaving
    currentResults = entry.results;
    filteredResults = currentResults.slice();
    totalCount = entry.total;
    serverOffset = entry.offset;
    currentMeta = entry.meta || {};
    currentFilters = entry.filters || currentFilters;
    lastSuccessParams = entry.params || "";
    lastPending = entry.pending || [];
    loanTotal = entry.loanTotal;
    serverPrefixKeys = new Set(entry.prefixKeys);
    loanPageKeys = new Set(entry.loanKeys);
    holdingsPending = !!entry.unfinished;
    if (searchTopInput && refineToggle) {
        refineToggle.checked = !!entry.refining;
        searchTopInput.value = entry.input;
        searchTopInput.placeholder = entry.refining ? "결과 내 재검색" : "검색어를 입력하세요";
        if (searchTopBtn) searchTopBtn.textContent = entry.refining ? "재검색" : "검색";
    }
    setSearchEmpty(false);
    if (searchPageEl) searchPageEl.classList.add("has-results");
    const resultsDiv = document.getElementById("results");
    resultsDiv.replaceChildren();
    renderIndex = 0;
    renderMore({limit: entry.shown});
    restoreCards(resultsDiv, entry);
    if (entry.notHeld) notHeldShownId = entry.notHeld.id; // seen before leaving
    renderNotHeld(entry.notHeld);
    updateFilterSummary();
    document.getElementById("load-more").onclick = loadMoreFromServer;
    if (entry.unfinished) fetchSearch(currentQueryText, refineQueryText, {resume: true});
    else {
        showLoanOutcome();
        renderMoreButton();
        startMyAvailability();
    }
    keepReturnPlace(entry.place);
    return true;
}

// The cards' order on screen and the 내 도서관 answers they already had.
function restoreCards(resultsDiv, entry) {
    const cards = new Map([...resultsDiv.querySelectorAll(".js-book-card[data-group-key]")].map(card => [card.dataset.groupKey, card]));
    const sameLibraries = entry.libraries === savedLibrarySignature();
    entry.cards.forEach(saved => {
        const card = cards.get(saved.key);
        if (!card) return;
        resultsDiv.appendChild(card);
        if (!sameLibraries || !saved.kind) return;
        card.dataset.myAvailAsked = "1";
        card.dataset.myAvailSent = "1";
        card.dataset.myAvailHoldings = saved.holdings;
        card.dataset.myAvailKind = saved.kind;
        setAvailLine(card, saved.text, saved.kind !== "wait");
        card.querySelector(".meta-avail-text")?.classList.remove("is-fresh");
    });
}

function keepReturnPlace(place) {
    if (!place) return;
    const card = [...document.querySelectorAll("#results .js-book-card[data-group-key]")].find(item => item.dataset.groupKey === place.key);
    if (!card) return;
    let at = null;
    const hold = () => {
        if (at !== null && Math.abs(window.scrollY - at) > 1) return; // the reader has moved since
        window.scrollBy({top: card.getBoundingClientRect().top - place.top, behavior: "instant"});
        at = window.scrollY;
    };
    window.history.scrollRestoration = "manual";
    hold();
    // Once more when fonts and pictures are in, then the browser takes over again.
    window.addEventListener("load", () => setTimeout(() => {
        hold();
        window.history.scrollRestoration = "auto";
    }, 0), {once: true});
}

function renderMoreButton() {
    const loadMoreBtn = document.getElementById('load-more');
    if (!loadMoreBtn) return;
    const canLoadMore = !holdingsPending && (loanOnly
        ? filteredResults.slice(renderIndex).some(book => !loanHides(book)) || loanMoreOnServer()
        : renderIndex < filteredResults.length || (totalCount > 0 && serverOffset < totalCount));
    loadMoreBtn.style.display = canLoadMore ? "block" : "none";
    if (!canLoadMore) setLoadMoreLoading(false);
}

// Number of libraries in this answer that hold the book. It comes with the
// search response, so showing it costs no extra request.
// One library, however many ways it lends (seocho + seocho_subs = 서초 1곳), as on the book page.
function placeKey(code) {
    return String(code || "").trim().replace(/_(owned|subs)$/, "");
}

function holdingLibraryCount(book) {
    const libraries = Array.isArray(book && book.libraries) ? book.libraries : [];
    const codes = new Set(libraries.map(lib => lib && placeKey(lib.code || lib.library_code)).filter(Boolean));
    if (codes.size) return codes.size;
    const total = Number(book && book.counts && book.counts.total);
    return Number.isFinite(total) && total > 0 ? Math.floor(total) : 0;
}

// The numbers already in the search answer (2-7), the same with "대출 가능만"
// on or off: "대출 가능 3곳", "모두 대출 중 · 도서관 2곳", or "도서관 5곳" when not known.
function holdingsLabel(book) {
    const count = holdingLibraryCount(book);
    const state = bookLoanState(book);
    if (state === "yes") return `대출 가능 ${loanLibraryCount(book)}곳`;
    // While libraries are still answering (2-3b) one of them may still lend it.
    if (state === "no" && count && !holdingsPending) return `모두 대출 중 · 도서관 ${count}곳`;
    return count ? `도서관 ${count}곳` : "";
}

// ---- 2-7 "대출 가능만" ----
// One library, by library_status.js availability (the detail page's rule):
// a free copy with nobody waiting lends now; subscription reads now; no numbers = unknown.
function libraryLoanState(lib) {
    if (!lib || typeof lib !== "object") return "unknown";
    if (lib.service_type === "Subscription") return "yes";
    const result = lib.loan && loanStatus ? loanStatus.availability(lib.loan) : null;
    if (!result) return "unknown";
    return result.available ? "yes" : "no";
}

// One book: any library lends now = yes; every library gave numbers and all are out = no; else unknown.
function bookLoanState(book) {
    const states = (Array.isArray(book && book.libraries) ? book.libraries : []).map(libraryLoanState);
    if (states.includes("yes")) return "yes";
    if (!states.length || states.includes("unknown")) return "unknown";
    return "no";
}

function loanLibraryCount(book) {
    const libraries = Array.isArray(book && book.libraries) ? book.libraries : [];
    return new Set(libraries.filter(lib => libraryLoanState(lib) === "yes").map(lib => placeKey(lib.code) || lib.short)).size;
}

// Only books confirmed out everywhere are hidden; unknown ones always stay.
function loanHides(book) {
    return loanOnly && bookLoanState(book) === "no";
}

function loanVisibleCount() {
    return currentResults.filter(book => bookLoanState(book) !== "no").length;
}

function loanStatusText() {
    const known = !holdingsPending && !searchController && loanTotal !== null;
    const count = known ? Math.max(loanTotal, loanVisibleCount()) : loanVisibleCount();
    return `${searchStatusLabel()}대출 가능 ${count.toLocaleString()}권`;
}

// How many raw places renderMore must take to place `visible` visible books.
function loanRenderSpan(visible) {
    if (!loanOnly) return visible;
    let end = renderIndex, shown = 0;
    while (end < filteredResults.length && shown < visible) {
        if (!loanHides(filteredResults[end])) shown++;
        end++;
    }
    return end - renderIndex;
}

// Remembers which books came from where in the stored answer, so a loan=1
// page can start right after the lendable books already on hand.
function noteServerPage(data, items, fromLoanPage, fresh) {
    if (fresh) {
        serverPrefixKeys = new Set();
        loanPageKeys = new Set();
    }
    const pageSize = Number(data && data.page_size);
    const own = items.slice(0, Number.isFinite(pageSize) ? pageSize : items.length).map(bookKey);
    own.forEach(key => (fromLoanPage ? loanPageKeys : serverPrefixKeys).add(key));
    const total = Number(data && data.loan_total);
    if (Number.isFinite(total)) loanTotal = total;
}

function loanListOffset() {
    const keys = new Set(loanPageKeys);
    currentResults.forEach(book => {
        const key = bookKey(book);
        if (serverPrefixKeys.has(key) && bookLoanState(book) !== "no") keys.add(key);
    });
    return keys.size;
}

function loanMoreOnServer() {
    return loanTotal !== null && loanListOffset() < loanTotal;
}

function visibleCardCount() {
    return [...document.getElementById("results").querySelectorAll(".js-book-card")].filter(card => !card.hidden).length;
}

function booksByCardKey() {
    const map = new Map();
    currentResults.forEach(book => {
        map.set(bookKey(book), book);
        (book.group_aliases || []).forEach(alias => { if (!map.has(alias)) map.set(alias, book); });
    });
    return map;
}

function setCardHoldings(card, book) {
    updateAvailLine(card, book);
}

// The switch was pressed: hide loaned cards where they are (or show them all
// again) and relabel the counts. No card moves.
function applyLoanToCards() {
    const books = booksByCardKey();
    document.getElementById("results").querySelectorAll(".js-book-card[data-group-key]").forEach(card => {
        const book = books.get(card.dataset.groupKey);
        if (!book) return;
        const hide = loanHides(book);
        card.hidden = hide;
        if (hide) card.setAttribute("data-loan-hidden", "");
        else card.removeAttribute("data-loan-hidden");
        setCardHoldings(card, book);
    });
}

// Books arrived while "대출 가능만" is on: a card on screen never disappears or
// moves; a hidden book that a later library can lend joins at the bottom.
function keepLoanCardsInPlace() {
    if (!loanOnly) return;
    const resultsDiv = document.getElementById("results");
    const books = booksByCardKey();
    resultsDiv.querySelectorAll(".js-book-card[data-loan-hidden]").forEach(card => {
        const book = books.get(card.dataset.groupKey);
        if (!book || loanHides(book)) return;
        card.hidden = false;
        card.removeAttribute("data-loan-hidden");
        card.classList.add("is-new");
        setCardHoldings(card, book);
        resultsDiv.appendChild(card);
    });
}

// "확인하지 못했습니다" line for the zero case, same words as the search outcome.
function uncheckedLibrariesLine() {
    const meta = currentMeta || {};
    const missed = failedSearchLibraryCount();
    const partNote = incompleteLibraryNote();
    const line = uncheckedOnlyLine(meta, missed);
    if (!partNote) return line;
    return {text: [line && line.text, partNote].filter(Boolean).join(" "), retry: true};
}

function uncheckedOnlyLine(meta, missed) {
    if (!meta.partial || !missed) return null;
    if (!realFailedLibraryCount()) {
        const note = unavailableLibraryNote();
        return note ? {text: note, retry: false} : null;
    }
    const names = [...(meta.failed_library_names || []), ...(meta.unavailable_library_names || [])].filter(Boolean);
    const named = missed <= 4 && names.length === missed;
    return {text: named ? `도서관 ${missed}곳(${names.join("·")})은 확인하지 못했어요.` : `도서관 ${missed}곳은 확인하지 못했어요.`, retry: true};
}

function showLoanZero() {
    const hidden = Math.max(0, (totalCount || currentResults.length) - (loanTotal || 0)) || currentResults.length;
    document.getElementById("status").textContent = `${searchStatusLabel()}대출 가능 0권`;
    document.getElementById("load-more").style.display = "none";
    const gap = uncheckedLibrariesLine();
    showSearchFeedback(`지금 대출 가능한 책이 없어요.${gap ? ` ${gap.text}` : ""}`, {retry: !!(gap && gap.retry), loanOff: hidden});
}

function loanBookCounts() {
    const hidden = loanOnly ? currentResults.filter(book => bookLoanState(book) === "no").length : 0;
    return {shown: currentResults.length - hidden, hidden};
}

// Fills the first page up to PAGE_SIZE visible books: placed-but-unshown
// books first, then the stored answer's loan=1 page. No library is asked.
async function fillLoanPage() {
    if (!loanOnly || searchController || holdingsPending) return;
    const need = PAGE_SIZE - visibleCardCount();
    if (need > 0) renderMore({visible: need});
    if (visibleCardCount() < PAGE_SIZE && loanMoreOnServer()) await loadMoreFromServer();
    renderMoreButton();
    showLoanOutcome();
}

function showLoanOutcome() {
    if (searchController || holdingsPending || !currentResults.length) return;
    document.getElementById("status").innerText = loanOnly ? loanStatusText()
        : `${searchStatusLabel()}검색 결과 ${(totalCount || currentResults.length).toLocaleString()}권`;
    showSearchOutcome();
}

function setLoanOnly(on) {
    if (loanOnly === on) return;
    loanOnly = on;
    const toggle = document.getElementById("loan-toggle");
    if (toggle && toggle.checked !== on) toggle.checked = on;
    const duringSearch = !!searchController || holdingsPending;
    syncSearchPageUrl(currentQueryText, refineQueryText);
    applyLoanToCards();
    const counts = loanBookCounts();
    trackSearch("loan_filter", {state: on ? "on" : "off", shown: counts.shown, hidden: counts.hidden, during_search: duringSearch});
    if (duringSearch) {
        if (holdingsPending) showPendingLibraries(lastPending);
        return;
    }
    renderMoreButton();
    showLoanOutcome();
    if (on) fillLoanPage();
}

function hydrateSearchCardSummaries() {
    const cards = Array.from(document.querySelectorAll(".js-book-card[data-summary-url]"))
        .filter(card => !summaryHydrateStarted.has(card.dataset.summaryUrl))
        .slice(0, CARD_SUMMARY_HYDRATE_LIMIT);

    cards.forEach(card => {
        const summaryUrl = card.dataset.summaryUrl;
        if (!summaryUrl) return;
        summaryHydrateStarted.add(summaryUrl);
        fetch(summaryUrl)
            .then(res => res.ok ? res.json() : null)
            .then(data => {
                if (!data) return;
                if (data.live_detail_url) {
                    card.dataset.liveDetailUrl = data.live_detail_url;
                }
                card.removeAttribute("data-summary-url");
            })
            .catch(err => console.error(err));
    });
}

function setLoadMoreLoading(isLoading) {
    const loadMoreBtn = document.getElementById('load-more');
    if (!loadMoreBtn) return;
    if (!loadMoreBtn.dataset.label) {
        loadMoreBtn.dataset.label = loadMoreBtn.textContent.trim();
    }
    if (isLoading) {
        loadMoreBtn.classList.add("is-loading");
        loadMoreBtn.disabled = true;
        loadMoreBtn.innerHTML = '<span class="load-more-spinner" aria-hidden="true"></span><span class="load-more-text">불러오는 중...</span>';
    } else {
        loadMoreBtn.classList.remove("is-loading");
        loadMoreBtn.disabled = false;
        loadMoreBtn.textContent = loadMoreBtn.dataset.label || "더 보기";
    }
}

async function loadMoreFromServer() {
    if (!currentQueryText || loadMoreInFlight || searchController) return;
    if (loanOnly) {
        // Books already on hand that lend (or may) come first, then the stored answer's loan=1 page.
        const waiting = filteredResults.slice(renderIndex).filter(book => !loanHides(book)).length;
        if (waiting) renderMore();
        if (waiting >= PAGE_SIZE || !loanMoreOnServer()) {
            renderMoreButton();
            return;
        }
    } else if (renderIndex < filteredResults.length) {
        // Late books that did not fit the first page come first.
        const waiting = filteredResults.length - renderIndex;
        renderMore();
        if (waiting >= PAGE_SIZE || !(totalCount > 0 && serverOffset < totalCount)) return;
    }
    const loanPage = loanOnly;
    loadMoreInFlight = true;
    setLoadMoreLoading(true);
    const generation = searchGeneration;
    const controller = new AbortController();
    loadMoreController = controller;
    const params = new URLSearchParams({query: currentQueryText, field: selectedField, limit: String(PAGE_SIZE),
        offset: String(loanPage ? loanListOffset() : serverOffset)});
    if (refineQueryText) params.set("refine", refineQueryText);
    if (selectedProviders.size) params.set("providers", [...selectedProviders].join(","));
    if (selectedLibraries.size) params.set("libraries", [...selectedLibraries].join(","));
    if (loanPage) params.set("loan", "1");
    try {
        const response = await fetch(`${SEARCH_API_ENDPOINT}?${params}`, {signal: controller.signal});
        if (!response.ok) throw new Error("search_failed");
        const data = await response.json();
        if (generation !== searchGeneration) return;
        if (data.error) throw new Error("search_failed");
        const pageItems = Array.isArray(data.items) ? data.items : [];
        const pageSize = Number(data.page_size);
        // A loan=1 page is a different list; the place in the full answer stays where it was.
        if (!loanPage) serverOffset += Number.isFinite(pageSize) ? pageSize : pageItems.length;
        noteServerPage(data, pageItems, loanPage, false);
        // Books placed early sit out of server order; never show one twice.
        const shown = new Set(currentResults.map(bookKey));
        const items = pageItems.filter(book => !shown.has(bookKey(book)));
        currentMeta = data.meta || {};
        showSearchFeedback("");
        if (!pageItems.length) {
            document.getElementById('load-more').style.display = "none";
            showSearchOutcome();
            return;
        }
        const totalValue = Number(data.total);
        if (!loanPage && Number.isFinite(totalValue)) totalCount = totalValue;
        currentResults = currentResults.concat(items);
        buildFilters(currentResults, data.filters || null);
        applyFilters(false);
        showSearchOutcome();
    } catch (error) {
        if (error.name === "AbortError" || generation !== searchGeneration) return;
        showSearchFeedback("나머지 검색 결과를 불러오지 못했어요. 더 보기를 다시 눌러 주세요.");
    } finally {
        if (generation === searchGeneration) {
            setLoadMoreLoading(false);
            loadMoreInFlight = false;
            loadMoreController = null;
        }
    }
}

document.addEventListener("click", (event) => {
    const shelfButton = event.target.closest(".js-shelf-add");
    if (shelfButton) {
        event.preventDefault();
        event.stopPropagation();
        if (!shelfPicker) return;
        const key = shelfButton.getAttribute("data-shelf-key");
        const book = renderedBooksByShelfKey.get(key);
        if (!book) return;
        shelfPicker.open(book);
        return;
    }

    const card = event.target.closest(".js-book-card");
    if (!card) return;
    if (card.dataset.myAvailKind === "loan" || card.dataset.myAvailKind === "read") {
        trackSearch("my_library_available_click", {kind: card.dataset.myAvailKind, library_count: savedLibraryCount()});
    }
    const liveUrl = card.getAttribute("data-live-detail-url");
    if (liveUrl) {
        handOffCover(liveUrl, card.querySelector(".thumb img"));
        navigateToDetail(liveUrl);
        return;
    }
    const id = card.getAttribute("data-book-id");
    if (!id) return;
    navigateToDetail(`/book/${id}`);
});

document.addEventListener("keydown", (event) => {
    if (event.target.closest(".js-shelf-add")) return;
    if (event.key !== "Enter" && event.key !== " ") return;
    const card = event.target.closest(".js-book-card");
    if (!card) return;
    event.preventDefault();
    card.click();
});

window.addEventListener("soulib:shelf-changed", syncShelfButtons);

document.addEventListener("DOMContentLoaded", () => {
    const params = new URLSearchParams(window.location.search);
    const q = (params.get("q") || params.get("query") || "").trim();
    selectedProviders = new Set((params.get("providers") || "").split(",").filter(Boolean));
    selectedLibraries = new Set(libraryPreferences ? libraryPreferences.selection(params) : (params.get("libraries") || "").split(",").filter(Boolean));
    const field = (params.get("field") || "").trim();
    if (_isValidSearchField(field)) selectedField = field;
    updateFilterSummary();
    updateLibraryScope();
    if (!q) return;
    refineQueryText = (params.get("refine") || "").trim();

    const input = document.getElementById("query");
    if (input) input.value = q;
    currentQueryText = q;
    if (!restoreSearchReturn()) fetchSearch(q, refineQueryText);
});
let leftUnfinished = false;
let leftLibraries = "";
window.addEventListener("pagehide", () => {
    saveSearchReturn();
    leftUnfinished = !!searchController || holdingsPending;
    leftLibraries = savedLibrarySignature();
    // Asked again once on return; a broken connection would otherwise retry on its own as well.
    if (searchController) searchController.abort();
});
// The browser brought the whole page back as it was: only what changed meanwhile is brought up to date.
window.addEventListener("pageshow", event => {
    if (!event.persisted || !currentQueryText) return;
    syncShelfButtons();
    mySavedLibraries = libraryPreferences ? libraryPreferences.read() : [];
    if (savedLibrarySignature() !== leftLibraries) {
        updateMyLibraryRow();
        restartMyAvailability();
    }
    if (leftUnfinished) fetchSearch(currentQueryText, refineQueryText, {resume: currentResults.length > 0});
});

const refineToggle = document.getElementById("refine-toggle");
const searchTopInput = document.getElementById("query");
const searchTopBtn = document.querySelector(".search-top-btn");

function isRefineMode() {
    return !!(refineToggle && refineToggle.checked);
}

function syncRefineUI() {
    if (!searchTopInput) return;
    if (isRefineMode()) {
        searchTopInput.placeholder = "결과 내 재검색";
        if (searchTopBtn) searchTopBtn.textContent = "재검색";
        if (currentQueryText && searchTopInput.value.trim() === currentQueryText) {
            searchTopInput.value = refineQueryText || "";
        }
        searchTopInput.focus();
    } else {
        searchTopInput.placeholder = "검색어를 입력하세요";
        if (searchTopBtn) searchTopBtn.textContent = "검색";
        if (currentQueryText) searchTopInput.value = currentQueryText;
        if (currentQueryText && refineQueryText) {
            refineQueryText = "";
            fetchSearch(currentQueryText, "");
        }
    }
}

function runTopSearch() {
    if (!searchTopInput) return;
    const value = searchTopInput.value.trim();
    if (isRefineMode()) {
        if (!currentQueryText) {
            alert("먼저 검색어를 입력해 검색을 시작해주세요.");
            return;
        }
        if (!value) {
            alert("결과 내 재검색어를 입력해주세요.");
            return;
        }
        refineQueryText = value;
        fetchSearch(currentQueryText, refineQueryText);
        return;
    }
    search();
}

if (refineToggle) {
    refineToggle.addEventListener("change", syncRefineUI);
    syncRefineUI();
}

const loanToggle = document.getElementById("loan-toggle");
if (loanToggle) {
    loanToggle.checked = loanOnly;
    loanToggle.addEventListener("change", () => setLoanOnly(loanToggle.checked));
}
document.getElementById("search-loan-off")?.addEventListener("click", () => {
    trackNoticeAction("show_on_loan");
    setLoanOnly(false);
});


// filter sheet
let currentSheet = null; // field, provider, library, mylib
let sheetTrigger = null;

const SHEET_LABELS = {
    field: "검색 대상",
    provider: "공급사",
    library: "도서관",
};

// One sheet, two uses: the filter (tabs, 확인) and 내 도서관 (no tabs, 저장).
function showSheet(mode, trigger, initialFocus) {
    const sheet = document.getElementById("filter-sheet");
    const overlay = document.getElementById("sheet-overlay");
    const mine = mode === "mylib";
    sheet.classList.toggle("is-mylib", mine);
    document.getElementById("sheet-title").textContent = mine ? "내 도서관" : "필터";
    document.getElementById("sheet-note").hidden = !mine;
    document.getElementById("sheet-confirm").textContent = mine ? "저장" : "확인";
    document.querySelectorAll(".sheet-tab").forEach(btn => {
        btn.classList.toggle("active", btn.dataset.type === currentSheet);
    });
    renderSheetOptions(currentSheet);
    overlay.classList.add("show");
    sheet.classList.add("show");
    sheet.setAttribute("aria-hidden", "false");
    sheet.removeAttribute("inert");
    if (trigger) trigger.setAttribute("aria-expanded", "true");
    sheetTrigger = trigger;
    if (window.SoulibDialog) window.SoulibDialog.open(sheet, {trigger, backdrop: overlay, onClose: closeSheet, initialFocus});
}

function openFilterSheet(type) {
    currentSheet = type || "field";
    tempSelectedProviders = new Set(selectedProviders);
    tempSelectedLibraries = new Set(selectedLibraries);
    tempSelectedField = selectedField;
    // temp selection applies only on confirm
    showSheet("filter", filterSummary);
}

// 내 도서관: starts from the saved list; only 저장 changes it (취소, 닫기 and a
// tap outside leave it as it is).
function openMyLibrarySheet() {
    if (!libraryPreferences) return;
    currentSheet = "mylib";
    tempMyLibraries = new Set(libraryPreferences.savedCodes());
    showSheet("mylib", document.getElementById("my-library-edit"), document.getElementById("sheet-title"));
}

function closeSheet() {
    const overlay = document.getElementById("sheet-overlay");
    const sheet = document.getElementById("filter-sheet");
    overlay.classList.remove("show");
    sheet.classList.remove("show");
    sheet.setAttribute("aria-hidden", "true");
    sheet.setAttribute("inert", "");
    currentSheet = null;
    if (sheetTrigger) sheetTrigger.setAttribute("aria-expanded", "false");
    if (window.SoulibDialog) window.SoulibDialog.close(sheet);
}

function saveMyLibraries() {
    const codes = [...tempMyLibraries];
    const saved = libraryPreferences.replace(codes);
    closeSheet();
    // The change event redraws the row and asks the cards again.
    if (saved) trackSearch("my_library_save", {source: "search_row", action: "set", count: codes.length});
}

function applySheet() {
    if (!currentSheet) return closeSheet();
    if (currentSheet === "mylib") return saveMyLibraries();
    selectedField = tempSelectedField || "title_author";
    selectedProviders = new Set(tempSelectedProviders);
    selectedLibraries = new Set(tempSelectedLibraries);
    librariesExplicit = true;
    closeSheet();
    updateLibraryScope();
    updateFilterSummary();
    syncSearchPageUrl(currentQueryText, refineQueryText);
    if (currentQueryText) {
        fetchSearch(currentQueryText, refineQueryText);
    } else {
        document.getElementById("status").textContent = "";
        showSearchFeedback("");
        setSearchEmpty(true);
    }
}

function renderSheetOptions(type) {
    const labelEl = document.getElementById("sheet-label");
    const optsEl = document.getElementById("sheet-options");
    labelEl.textContent = SHEET_LABELS[type] || "";
    optsEl.innerHTML = "";
    if (type === "field") {
        const options = [
            { value: "title_author", label: "제목+저자(기본)" },
            { value: "title", label: "제목" },
            { value: "author", label: "저자" },
            { value: "publisher", label: "출판사" },
        ];
        options.forEach(opt => {
            optsEl.insertAdjacentHTML("beforeend", `
                <label><input type="radio" name="sheet-field" data-type="field" value="${opt.value}" ${tempSelectedField===opt.value?'checked':''} />
                ${opt.label}</label>
            `);
        });
    } else if (type === "provider") {
        const items = currentFilters.providers.length
            ? currentFilters.providers
            : Array.from(new Set(currentResults.map(r => r.provider).filter(Boolean).map(providerLabel))).sort();
        items.forEach(val => {
            const checked = tempSelectedProviders.has(val) ? "checked" : "";
            optsEl.insertAdjacentHTML("beforeend", `
                <label><input type="checkbox" data-type="provider" value="${escapeAttr(val)}" ${checked} /> ${escapeHtml(val)}</label>
            `);
        });
    } else if (type === "library" || type === "mylib") {
        optsEl.innerHTML = libraryPickHtml(type, type === "mylib" ? tempMyLibraries : tempSelectedLibraries);
    }
    optsEl.querySelectorAll("input").forEach(input => {
        input.addEventListener("change", (e) => {
            const value = e.target.value;
            const t = e.target.dataset.type;
            if (t === "field") {
                tempSelectedField = value;
            } else if (t === "provider") {
                if (e.target.checked) tempSelectedProviders.add(value);
                else tempSelectedProviders.delete(value);
            } else if (t === "library" || t === "mylib") {
                const set = t === "mylib" ? tempMyLibraries : tempSelectedLibraries;
                if (e.target.checked) set.add(value);
                else set.delete(value);
            }
        });
    });
}

// Both library lists: one row per place, a 소장 and a 구독 box (one library each).
// Tapping a name does nothing; each box is its own 44px target.
function libraryPickHtml(type, selected) {
    const rows = libraryPreferences ? libraryPreferences.rows() : [];
    const cell = (row, kind) => {
        const code = row[kind];
        if (!code) return '<span class="lib-pick-cell" aria-hidden="true"></span>';
        const label = `${row.name} ${kind === "owned" ? "소장" : "구독"}`;
        return `<label class="lib-pick-cell"><input type="checkbox" data-type="${type}" value="${escapeAttr(code)}" aria-label="${escapeAttr(label)}"${selected.has(code) ? " checked" : ""} /></label>`;
    };
    // A code from an older link that is not in the list still shows, so it can be unchecked.
    const known = new Set(rows.flatMap(row => [row.owned, row.subs]).filter(Boolean));
    const extra = [...selected].filter(code => !known.has(code)).map(code => ({name: code, owned: code, subs: ""}));
    return `<div class="lib-pick" role="group" aria-label="${type === "mylib" ? "내 도서관" : "도서관"}">
            <div class="lib-pick-head" aria-hidden="true"><span></span><span>소장<small>빌려서 읽기</small></span><span>구독<small>바로 읽기</small></span></div>
            ${rows.concat(extra).map(row => `<div class="lib-pick-row"><span class="lib-pick-name">${escapeHtml(row.name)}</span>${cell(row, "owned")}${cell(row, "subs")}</div>`).join("")}
        </div>`;
}

const searchTopForm = document.getElementById('search-top-form');
if (searchTopForm) {
    searchTopForm.addEventListener('submit', (e) => {
        e.preventDefault();
        runTopSearch();
    });
}

document.querySelectorAll(".sheet-tab").forEach(btn => {
    btn.addEventListener("click", () => {
        currentSheet = btn.dataset.type;
        document.querySelectorAll(".sheet-tab").forEach(b => {
            b.classList.toggle("active", b.dataset.type === currentSheet);
        });
        renderSheetOptions(currentSheet);
    });
});

function updateFilterSummary() {
    if (!filterSummary) return;
    const active = hasSearchFilters();
    filterSummary.classList.toggle("has-filters", active);
    filterSummary.setAttribute("aria-label", active ? "필터 (선택됨)" : "필터");
}

// "도서관 6곳 · 전체 보기": only for a search narrowed in the filter (counted by library code).
function updateLibraryScope() {
    const row = document.getElementById("library-scope");
    row.hidden = !selectedLibraries.size;
    document.getElementById("library-scope-label").textContent = `고른 도서관 ${selectedLibraries.size}곳에서 찾은 결과`;
    updateMyLibraryRow();
}

// 내 도서관 notice box: "내 도서관을 정하면 … · 정하기" before, "내 도서관 강북·마포 · 바꾸기"
// after (one name per place). Shown with results only (CSS); hidden where the browser cannot
// save. The sentence wraps to two lines on narrow phones, never cut short or swapped.
function updateMyLibraryRow() {
    const row = document.getElementById("my-library-row");
    if (!row) return;
    row.hidden = !myLibraryStorable;
    if (!myLibraryStorable) return;
    const names = libraryPreferences.names().slice().sort((a, b) => a.localeCompare(b, "ko"));
    const label = document.getElementById("my-library-label");
    label.textContent = names.length ? `내 도서관 ${names.join("·")}` : MY_LIBRARY_INVITE;
    document.getElementById("my-library-edit").textContent = names.length ? "바꾸기" : "정하기";
}

// Notice-box text buttons: which action, from which kind of page. No search words or address.
function trackNoticeAction(action) {
    trackSearch("notice_action_click", {action});
}
document.getElementById("my-library-edit").addEventListener("click", () => {
    const label = document.getElementById("my-library-edit").textContent.trim();
    trackNoticeAction(label === "바꾸기" ? "change_library" : "set_library");
    openMyLibrarySheet();
});
window.addEventListener("soulib:library-preferences-changed", () => {
    updateMyLibraryRow();
    restartMyAvailability();
});
document.getElementById("library-scope-all").addEventListener("click", () => {
    trackNoticeAction("show_all");
    selectedLibraries = new Set();
    librariesExplicit = true;
    updateLibraryScope();
    updateFilterSummary();
    syncSearchPageUrl(currentQueryText, refineQueryText);
    if (currentQueryText) fetchSearch(currentQueryText, refineQueryText);
});

document.getElementById("search-retry").addEventListener("click", () => {
    trackNoticeAction("retry");
    if (currentQueryText) fetchSearch(currentQueryText, refineQueryText);
});
document.getElementById("search-reset-filters").addEventListener("click", () => {
    trackNoticeAction("clear_filter");
    resetFilters();
});
