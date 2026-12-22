const shelfItems = document.getElementById("shelf-items");
const shelfEmpty = document.getElementById("shelf-empty");
const shelfCount = document.getElementById("shelf-count");
const shelfViewSwitch = document.querySelector(".shelf-view-switch");
const shelfClear = document.getElementById("shelf-clear");
const shelfListCount = document.getElementById("shelf-list-count");
const shelfListTabs = document.getElementById("shelf-list-tabs");
const shelfListTitle = document.getElementById("shelf-list-title");
const shelfListDesc = document.getElementById("shelf-list-desc");
const shelfCreateForm = document.getElementById("shelf-create-form");
const shelfCreateName = document.getElementById("shelf-create-name");
const shelfCreateToggle = document.getElementById("shelf-create-toggle");
const shelfManageToggle = document.getElementById("shelf-manage-toggle");
const shelfManageActions = document.getElementById("shelf-manage-actions");
const shelfRename = document.getElementById("shelf-rename");
const shelfDeleteList = document.getElementById("shelf-delete-list");
const shelfShare = document.getElementById("shelf-share");
const shelfSharePanel = document.getElementById("shelf-share-panel");
const shelfShareUrl = document.getElementById("shelf-share-url");
const shelfCopyShare = document.getElementById("shelf-copy-share");
const shelfShareStatus = document.getElementById("shelf-share-status");
const shelfBackup = document.getElementById("shelf-backup");
const shelfRestore = document.getElementById("shelf-restore");
const shelfRestoreFile = document.getElementById("shelf-restore-file");
const shelfBackupStatus = document.getElementById("shelf-backup-status");
const shelfViewButtons = Array.from(document.querySelectorAll("[data-shelf-view]"));
const shelfAvailabilityBar = document.getElementById("shelf-availability-bar");
const shelfAvailabilityCheck = document.getElementById("shelf-availability-check");
const shelfAvailabilityStatus = document.getElementById("shelf-availability-status");
const shelf = window.SoulibShelf;
const libraryStatus = window.SoulibLibraryStatus;
// Loan status is only asked when the reader presses the button, using the
// library identifiers saved with each book, so it never adds a search.
const AVAILABILITY_MAX_BOOKS = 60;
const AVAILABILITY_CONCURRENCY = 3;
// Upper bound on library requests per button press, so one click stays polite
// to the libraries even when nothing on a long shelf can be borrowed.
const AVAILABILITY_MAX_REQUESTS = 150;
const availabilityByKey = new Map();
const statusRequests = new Map();
let availabilityRunning = false;
const ACTIVE_LIST_KEY = "soulib.myShelf.activeList";
const VIEW_MODE_KEY = "soulib.myShelf.viewMode";
const VIEW_MODES = new Set(["grid3", "grid2", "list"]);
const MIN_COVER_SOURCE_WIDTH = 170;
const ICONS = {
    // The filled bookmark a saved search card shows (shelf_picker.js): every book here is saved,
    // and pressing it takes the book off this shelf.
    remove: '<svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor" aria-hidden="true"><path d="M6.75 3h10.5A2.75 2.75 0 0 1 20 5.75v14.1a1.1 1.1 0 0 1-1.67.94L12 16.96l-6.33 3.83A1.1 1.1 0 0 1 4 19.85V5.75A2.75 2.75 0 0 1 6.75 3Z"></path></svg>',
};

let activeListId = localStorage.getItem(ACTIVE_LIST_KEY) || "";
// A list like the search results unless the reader picked another view.
let shelfViewMode = localStorage.getItem(VIEW_MODE_KEY) || "list";
let manageOpen = false;
if (!VIEW_MODES.has(shelfViewMode)) shelfViewMode = "grid3";

function cleanText(value) {
    return String(value || "").trim();
}

function escapeHtml(value) {
    return String(value || "")
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#39;");
}

function escapeAttr(value) {
    return escapeHtml(value).replaceAll("`", "&#96;");
}

function coverCandidateUrls(book) {
    const urls = [];
    function addUrl(value) {
        const url = cleanText(value);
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

function coverHtml(book, className) {
    const urls = coverCandidateUrls(book);
    if (!urls.length) return `<div class="${className} shelf-no-cover">이미지 없음</div>`;
    return `
        <div class="${className}">
            <img src="${escapeAttr(urls[0])}" alt="" loading="lazy" data-cover-candidates="${escapeAttr(JSON.stringify(urls))}" data-cover-index="0" data-shelf-cover-key="${escapeAttr(book.key)}">
        </div>
    `;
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
    img.remove();
    parent.classList.add("shelf-no-cover");
    parent.textContent = "이미지 없음";
}

function persistLoadedCover(img) {
    const index = Number(img.getAttribute("data-cover-index") || 0);
    const key = img.getAttribute("data-shelf-cover-key") || "";
    if (index > 0 && key && shelf && typeof shelf.updateCover === "function") {
        shelf.updateCover(key, img.currentSrc || img.src);
    }
}

function bindCoverUpgrades(scope) {
    const root = scope || document;
    root.querySelectorAll("img[data-cover-candidates]:not([data-cover-bound])").forEach(img => {
        img.setAttribute("data-cover-bound", "1");
        img.addEventListener("error", () => {
            if (!nextCoverCandidate(img)) coverFallback(img);
        });
        img.addEventListener("load", () => {
            if (img.naturalWidth > 0 && img.naturalWidth < MIN_COVER_SOURCE_WIDTH && nextCoverCandidate(img)) return;
            persistLoadedCover(img);
        });
        if (img.complete && img.naturalWidth > 0 && img.naturalWidth < MIN_COVER_SOURCE_WIDTH) {
            nextCoverCandidate(img);
        } else if (img.complete && img.naturalWidth === 0 && img.getAttribute("src")) {
            // Already failed before this listener existed (a cached 404, or coming back to the page).
            if (!nextCoverCandidate(img)) coverFallback(img);
        }
    });
}

function ensureActiveList() {
    const lists = shelf.listAll();
    if (!lists.length) return "";
    if (!activeListId || !lists.some(list => list.id === activeListId)) {
        // Without a remembered choice, open the most recently changed shelf
        // that has books instead of an empty default shelf.
        const withBooks = lists
            .filter(list => (list.book_keys || []).length)
            .sort((a, b) => String(b.updated_at || "").localeCompare(String(a.updated_at || "")));
        activeListId = (withBooks[0] || lists[0]).id;
        localStorage.setItem(ACTIVE_LIST_KEY, activeListId);
    }
    return activeListId;
}

function setActiveList(listId) {
    activeListId = listId;
    localStorage.setItem(ACTIVE_LIST_KEY, activeListId);
    shelfSharePanel.hidden = true;
    shelfShareUrl.value = "";
    shelfShareStatus.textContent = "";
    if (shelfAvailabilityStatus && !availabilityRunning) shelfAvailabilityStatus.textContent = "";
    setManageOpen(false);
    renderShelf();
}

function setCreateFormOpen(open) {
    shelfCreateForm.hidden = !open;
    shelfCreateToggle.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) setManageOpen(false);
    if (open) shelfCreateName.focus();
}

function setManageOpen(open) {
    if (!shelfManageActions || !shelfManageToggle) return;
    manageOpen = Boolean(open);
    shelfManageActions.hidden = !open;
    shelfManageToggle.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) setCreateFormOpen(false);
    updateShelfViewState();
}

function updateShelfViewState() {
    const mode = VIEW_MODES.has(shelfViewMode) ? shelfViewMode : "list";
    shelfItems.classList.toggle("is-card", mode !== "list");
    shelfItems.classList.toggle("is-list", mode === "list");
    shelfItems.classList.toggle("is-grid-2", mode === "grid2");
    shelfItems.classList.toggle("is-grid-3", mode === "grid3");
    shelfItems.classList.toggle("is-managing", manageOpen);
    shelfViewButtons.forEach(button => {
        const selected = button.getAttribute("data-shelf-view") === mode;
        button.classList.toggle("is-active", selected);
        button.setAttribute("aria-pressed", selected ? "true" : "false");
    });
}

function setShelfViewMode(mode) {
    if (!VIEW_MODES.has(mode)) return;
    shelfViewMode = mode;
    localStorage.setItem(VIEW_MODE_KEY, shelfViewMode);
    updateShelfViewState();
}

function renderListTabs(lists) {
    shelfListCount.textContent = `${lists.length.toLocaleString()}개`;
    shelfListTabs.innerHTML = lists.map(list => {
        const selected = list.id === activeListId;
        const count = (list.book_keys || []).length;
        return `
            <button class="shelf-list-tab ${selected ? "is-active" : ""}"
                    type="button"
                    role="tab"
                    aria-selected="${selected ? "true" : "false"}"
                    data-shelf-list-id="${escapeAttr(list.id)}">
                <span>${escapeHtml(list.name)}</span>
                <small>${count.toLocaleString()}</small>
            </button>
        `;
    }).join("");
}

function renderShelf() {
    const lists = shelf.listAll();
    ensureActiveList();
    const activeList = shelf.getList(activeListId);
    const books = shelf.booksForList(activeListId);

    renderListTabs(lists);
    shelfListTitle.textContent = "담은 책";
    shelfListDesc.textContent = activeList && activeList.description ? activeList.description : "";
    shelfCount.textContent = `${books.length.toLocaleString()}권`;
    // Nothing to arrange yet: the 3열/2열/목록 switch shows once a book is in.
    if (shelfViewSwitch) shelfViewSwitch.hidden = books.length === 0;
    shelfEmpty.hidden = books.length > 0;
    shelfClear.hidden = books.length === 0;
    shelfShare.disabled = books.length === 0;
    shelfDeleteList.disabled = lists.length <= 1;
    shelfDeleteList.hidden = lists.length <= 1;
    updateShelfViewState();
    if (!books.length) {
        shelfSharePanel.hidden = true;
        shelfShareUrl.value = "";
        shelfShareStatus.textContent = "";
    }

    shelfItems.innerHTML = books.map(book => {
        const author = cleanText(book.author);
        const publisher = cleanText(book.publisher);
        const title = cleanText(book.title) || "제목 없음";
        const holding = shelf.countLabel(book);
        return `
            <article class="shelf-item">
                <a class="shelf-item-link" href="${escapeAttr(shelf.detailUrl(book))}" aria-label="${escapeAttr(`${title} 상세로 이동`)}">
                    ${coverHtml(book, "shelf-item-cover")}
                    <div class="shelf-book-main">
                        <h3 title="${escapeAttr(title)}">${escapeHtml(title)}</h3>
                        <div class="shelf-book-meta">
                            ${author || publisher ? `<span class="shelf-book-byline">${author ? `<span class="shelf-book-author">${escapeHtml(author)}</span>` : ""}${publisher ? `<span class="shelf-book-publisher">${author ? " · " : ""}${escapeHtml(publisher)}</span>` : ""}</span>` : ""}
                            <span class="shelf-book-holding">${escapeHtml(holding)}</span>
                            <span class="shelf-book-availability" data-availability-key="${escapeAttr(book.key)}" hidden></span>
                        </div>
                    </div>
                </a>
                <button class="shelf-remove-button" type="button" data-shelf-remove-key="${escapeAttr(book.key)}" aria-label="${escapeAttr(`${title} 서재에서 빼기`)}">${ICONS.remove}</button>
            </article>
        `;
    }).join("");
    updateShelfViewState();
    bindCoverUpgrades(shelfItems);
    if (shelfAvailabilityBar) shelfAvailabilityBar.hidden = !books.length || !libraryStatus;
    applyAvailability();
}

function libraryLabel(lib) {
    return cleanText(lib && (lib.short || lib.name || lib.code));
}

function requestLibraryStatus(url) {
    if (!statusRequests.has(url)) {
        const pending = fetch(url).then(res => {
            if (!res.ok) throw new Error("status_fetch_failed");
            return res.json();
        });
        pending.catch(() => statusRequests.delete(url));
        statusRequests.set(url, pending);
    }
    return statusRequests.get(url);
}

// Same order as the search card line (my_availability.js): the reader's own libraries
// first, with the search card's words, so a book reads the same on both screens
// ('서초 대출 중 · 대기 8명'). Only when none of them holds the book, or all of them are
// lending it out, are the other libraries asked; they stop at the first that can lend.
async function askLibrary(lib, book, budget) {
    if (budget.left <= 0) return undefined;
    budget.left -= 1;
    try {
        const data = await requestLibraryStatus(libraryStatus.url(lib, book.title));
        return libraryStatus.availability(data && data.status) || null;
    } catch (err) {
        return null;  // one library failing does not decide the book
    }
}

function savedLibraryHoldings(book) {
    const prefs = window.SoulibLibraryPreferences;
    const mine = window.SoulibMyAvailability;
    const saved = prefs ? prefs.read() : [];
    return saved.length && mine ? mine.savedHoldings(book, saved) : [];
}

async function checkOwnLibraries(book, holdings, budget) {
    const subscription = holdings.find(lib => libraryStatus.isSubscription(lib));
    if (subscription) return {state: "available", text: `${libraryLabel(subscription)} 바로 읽기`};
    let answered = 0;
    let minWait = null;
    let minWaitLib = null;
    for (const lib of holdings) {
        if (!libraryStatus.supported(lib)) continue;
        const result = await askLibrary(lib, book, budget);
        if (!result) continue;
        answered += 1;
        if (result.subscription) return {state: "available", text: `${libraryLabel(lib)} 바로 읽기`};
        if (result.available) return {state: "available", text: `${libraryLabel(lib)} 대출 가능`};
        if (minWait === null || result.reserved < minWait) {
            minWait = result.reserved;
            minWaitLib = lib;
        }
    }
    if (answered !== holdings.length) return null;
    return {state: "waiting", text: `${libraryLabel(minWaitLib)} 대출 중 · ${minWait > 0 ? `대기 ${minWait}명` : "대기 없음"}`};
}

async function checkBookAvailability(book, budget) {
    const prefs = window.SoulibLibraryPreferences;
    const libraries = (Array.isArray(book.libraries) ? book.libraries : []).filter(lib => !prefs?.isRetired?.(lib.code));
    if (!libraries.length) return {state: "unknown", reason: "legacy", text: "상세에서 확인해 주세요"};
    const holdings = savedLibraryHoldings(book);
    const own = holdings.length ? await checkOwnLibraries(book, holdings, budget) : null;
    if (own && own.state === "available") return own;
    const ownCodes = new Set(holdings.map(lib => lib.code));
    const others = libraries.filter(lib => !ownCodes.has(lib.code));
    const subscription = others.find(lib => libraryStatus.isSubscription(lib));
    const targets = others.filter(lib => libraryStatus.supported(lib));
    // My libraries are all lending it out: their line stays first, and another library
    // that can lend it now goes on a second line.
    if (own) {
        if (subscription) return {...own, borrowable: true, also: `${libraryLabel(subscription)} 바로 읽기`};
        for (const lib of targets) {
            const result = await askLibrary(lib, book, budget);
            if (result === undefined) break;
            if (result && (result.subscription || result.available)) {
                return {...own, borrowable: true, also: `${libraryLabel(lib)} ${result.subscription ? "바로 읽기" : "대출 가능"}`};
            }
        }
        return own;
    }
    if (subscription) return {state: "available", text: `${libraryLabel(subscription)} 바로 읽기`};
    if (!targets.length) return {state: "unknown", reason: "legacy", text: "상세에서 확인해 주세요"};
    let checked = 0;
    let asked = 0;
    let minWait = null;
    for (const lib of targets) {
        const result = await askLibrary(lib, book, budget);
        if (result === undefined) break;
        asked += 1;
        if (!result) continue;
        checked += 1;
        // 서울도서관·교육청 '전자책(구독형)': same wording as a subscription library.
        if (result.subscription) return {state: "available", text: `${libraryLabel(lib)} 바로 읽기`};
        if (result.available) return {state: "available", text: `${libraryLabel(lib)} 대출 가능`};
        minWait = minWait === null ? result.reserved : Math.min(minWait, result.reserved);
    }
    if (!asked) return {state: "unknown", reason: "budget", text: "아직 확인 못 함 · 다시 눌러 확인"};
    if (!checked) return {state: "unknown", reason: "failed", text: "확인 실패 · 상세에서 확인"};
    // "All loaned" only when every library holding the book answered.
    const prefix = checked === libraries.length ? "모두 대출 중" : "확인한 곳은 대출 중";
    return {state: "waiting", text: minWait > 0 ? `${prefix} · 최소 대기 ${minWait}명` : `${prefix} · 대기 없음`};
}

function availabilitySummary(books, total) {
    const results = books.map(book => availabilityByKey.get(book.key) || {});
    const available = results.filter(result => result.state === "available" || result.borrowable).length;
    const answered = results.filter(result => result.state === "available" || result.state === "waiting").length;
    const legacy = results.filter(result => result.reason === "legacy").length;
    const unknown = books.length - answered;
    if (!answered) {
        return legacy === books.length
            ? "예전에 담은 책은 여기서 바로 확인할 수 없어요. 상세 페이지에서 확인해 주세요."
            : "대출 상태를 확인하지 못했어요. 잠시 후 다시 시도해 주세요.";
    }
    const scope = total > books.length ? `앞의 ${books.length}권 중 ` : "";
    const head = available ? `${scope}${available}권은 지금 빌릴 수 있어요.` : `${scope}지금 바로 빌릴 수 있는 책이 없어요.`;
    return unknown ? `${head} ${unknown}권은 상세에서 확인해 주세요.` : head;
}

function applyAvailability() {
    document.querySelectorAll("[data-availability-key]").forEach(node => {
        const result = availabilityByKey.get(node.dataset.availabilityKey);
        node.hidden = !result;
        node.textContent = result ? result.text : "";
        if (result && result.also) {
            const also = document.createElement("span");
            also.className = "shelf-book-availability-also";
            also.textContent = result.also;
            // Screen readers hear 'Seocho waiting 8, Yangcheon can lend', not the two lines run together.
            const pause = document.createElement("span");
            pause.className = "sr-only";
            pause.textContent = ", ";
            node.append(pause, also);
        }
        node.dataset.state = result ? result.state : "";
    });
}

async function runAvailabilityCheck() {
    if (availabilityRunning || !libraryStatus) return;
    const listId = activeListId;
    const allBooks = shelf.booksForList(listId);
    const books = allBooks.slice(0, AVAILABILITY_MAX_BOOKS);
    if (!books.length) return;
    // Each press asks the libraries again; answers are shared only within one run.
    statusRequests.clear();
    const budget = {left: AVAILABILITY_MAX_REQUESTS};
    availabilityRunning = true;
    shelfAvailabilityCheck.disabled = true;
    let done = 0;
    const progress = () => {
        if (activeListId === listId) shelfAvailabilityStatus.textContent = `대출 상태 확인 중… ${done}/${books.length}권`;
    };
    progress();
    books.forEach(book => availabilityByKey.set(book.key, {state: "checking", text: "확인 중…"}));
    applyAvailability();
    let next = 0;
    const worker = async () => {
        while (next < books.length) {
            const book = books[next++];
            availabilityByKey.set(book.key, await checkBookAvailability(book, budget));
            done += 1;
            progress();
            applyAvailability();
        }
    };
    try {
        await Promise.all(Array.from({length: Math.min(AVAILABILITY_CONCURRENCY, books.length)}, worker));
        if (activeListId === listId) shelfAvailabilityStatus.textContent = availabilitySummary(books, allBooks.length);
    } finally {
        availabilityRunning = false;
        shelfAvailabilityCheck.disabled = false;
        if (activeListId !== listId) shelfAvailabilityStatus.textContent = "";
    }
}

if (shelfAvailabilityCheck) shelfAvailabilityCheck.addEventListener("click", runAvailabilityCheck);

async function copyShareUrl() {
    const url = shelfShareUrl.value;
    if (!url) return;
    try {
        await navigator.clipboard.writeText(url);
        shelfShareStatus.textContent = "링크를 복사했어요.";
    } catch (err) {
        shelfShareUrl.focus();
        shelfShareUrl.select();
        shelfShareStatus.textContent = "링크를 선택했어요.";
    }
}

function showShareLink(url) {
    shelfShareUrl.value = url;
    shelfShareUrl.hidden = !url;
    shelfCopyShare.hidden = !url;
}

// The server keeps the first 200 books of a shared shelf.
function shareOverflowPrompt(count) {
    const over = count - 200;
    return over > 0 ? `공유는 200권까지 돼요. 목록 아래쪽 ${over.toLocaleString()}권은 빠져요. 공유할까요?` : "";
}

async function shareActiveList() {
    const activeList = shelf.getList(activeListId);
    const allBooks = shelf.booksForList(activeListId);
    if (!activeList || !allBooks.length) return;
    const overflow = shareOverflowPrompt(allBooks.length);
    if (overflow && !window.confirm(overflow)) return;
    const books = allBooks.slice(0, 200);
    shelfShare.disabled = true;
    shelfShareStatus.textContent = "공유 링크 생성 중...";
    // The link box and its copy button appear only once there is a link to show.
    showShareLink("");
    shelfSharePanel.hidden = false;
    try {
        const response = await fetch("/api/shelves/share", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({
                list: {
                    id: activeList.id,
                    name: activeList.name,
                    description: activeList.description || "",
                },
                // Shared shelves keep only the book fields the server stores.
                books: books.map(({libraries, ...rest}) => rest),
            }),
        });
        const data = await response.json();
        if (!response.ok || data.error) throw new Error(data.error || "share_failed");
        if (!data.url) throw new Error("share_url_missing");
        showShareLink(data.url);
        shelfShareStatus.textContent = "공유 링크를 만들었어요.";
        await copyShareUrl();
        const sharedCount = Array.isArray(data.shelf && data.shelf.books) ? data.shelf.books.length : books.length;
        if (sharedCount < allBooks.length) {
            shelfShareStatus.textContent += ` ${allBooks.length.toLocaleString()}권 중 ${sharedCount.toLocaleString()}권이 담겼어요.`;
        }
    } catch (err) {
        console.error(err);
        shelfShareStatus.textContent = "공유 링크를 만들지 못했어요. 다시 시도해 주세요.";
    } finally {
        shelfShare.disabled = false;
    }
}

const SHELF_CREATE_FAILED = "서재를 저장하지 못했어요. 브라우저 저장 공간을 확인해 주세요.";

shelfCreateForm.addEventListener("submit", event => {
    event.preventDefault();
    let list = null;
    try {
        list = shelf.createList(shelfCreateName.value);
    } catch (err) {
        // Keep the typed name and the open form so the reader can retry.
        shelfBackupStatus.textContent = SHELF_CREATE_FAILED;
        return;
    }
    if (!list) return;
    if (shelfBackupStatus.textContent === SHELF_CREATE_FAILED) shelfBackupStatus.textContent = "";
    shelfCreateName.value = "";
    setCreateFormOpen(false);
    setActiveList(list.id);
});

shelfCreateToggle.addEventListener("click", () => {
    setCreateFormOpen(shelfCreateForm.hidden);
});

shelfManageToggle.addEventListener("click", () => {
    setManageOpen(shelfManageActions.hidden);
});

shelfViewButtons.forEach(button => {
    button.addEventListener("click", () => {
        setShelfViewMode(button.getAttribute("data-shelf-view"));
    });
});

shelfCreateName.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    shelfCreateName.value = "";
    setCreateFormOpen(false);
});

shelfListTabs.addEventListener("click", event => {
    const button = event.target.closest("[data-shelf-list-id]");
    if (!button) return;
    setActiveList(button.getAttribute("data-shelf-list-id"));
});

shelfItems.addEventListener("click", event => {
    const button = event.target.closest("[data-shelf-remove-key]");
    if (!button) return;
    shelf.removeFromList(button.getAttribute("data-shelf-remove-key"), activeListId);
    renderShelf();
});

shelfRename.addEventListener("click", () => {
    const activeList = shelf.getList(activeListId);
    if (!activeList) return;
    const nextName = window.prompt("서재 이름", activeList.name);
    if (nextName === null) return;
    const list = shelf.renameList(activeList.id, nextName);
    if (list) {
        setManageOpen(false);
        renderShelf();
    }
});

shelfDeleteList.addEventListener("click", () => {
    const activeList = shelf.getList(activeListId);
    if (!activeList) return;
    if (!window.confirm(`'${activeList.name}' 서재를 삭제할까요? 이 서재에만 담긴 책은 함께 사라져요.`)) return;
    shelf.deleteList(activeList.id);
    activeListId = "";
    ensureActiveList();
    setManageOpen(false);
    renderShelf();
});

shelfShare.addEventListener("click", () => {
    setManageOpen(false);
    shareActiveList();
});
shelfCopyShare.addEventListener("click", copyShareUrl);

shelfClear.addEventListener("click", () => {
    const activeList = shelf.getList(activeListId);
    const books = shelf.booksForList(activeListId);
    if (!activeList || !books.length) return;
    if (!window.confirm(`'${activeList.name}' 서재에서 모든 책을 뺄까요?`)) return;
    books.forEach(book => shelf.removeFromList(book.key, activeList.id));
    setManageOpen(false);
    renderShelf();
});

window.addEventListener("soulib:shelf-changed", renderShelf);

function createShelfBackup() {
    let objectUrl = "";
    try {
        const text = shelf.createBackup();
        objectUrl = URL.createObjectURL(new Blob([text], {type: "application/json;charset=utf-8"}));
        const link = document.createElement("a");
        link.href = objectUrl;
        link.download = `soulib-shelves-${new Date().toISOString().slice(0, 10)}.json`;
        document.body.appendChild(link);
        link.click();
        link.remove();
        shelfBackupStatus.textContent = "백업 파일을 만들었어요.";
    } catch (_) {
        shelfBackupStatus.textContent = "백업 파일을 만들지 못했어요. 다시 시도해 주세요.";
    } finally {
        if (objectUrl) window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
    }
}

async function restoreShelfFile(file) {
    if (!file) return;
    shelfRestore.disabled = true;
    shelfBackupStatus.textContent = "";
    try {
        if (file.size > shelf.BACKUP_MAX_BYTES) throw new Error("backup_invalid");
        const plan = await shelf.prepareRestore(await file.text());
        if (plan.duplicate) {
            shelfBackupStatus.textContent = "이미 가져온 서재예요.";
            return;
        }
        if (!window.confirm(`서재 ${plan.listCount}개, 책 ${plan.bookCount}권을 추가할까요? 기존 서재는 그대로 남아요.`)) return;
        const result = shelf.restoreBackup(plan);
        shelfBackupStatus.textContent = result.status === "duplicate" ? "이미 가져온 서재예요." : `서재 ${result.listCount}개를 추가했어요.`;
    } catch (error) {
        shelfBackupStatus.textContent = error.message === "backup_save_failed"
            ? "서재를 저장하지 못했어요. 기존 서재는 그대로예요."
            : "Soulib에서 저장한 백업 파일을 선택해 주세요.";
    } finally {
        shelfRestore.disabled = false;
        shelfRestoreFile.value = "";
        shelfRestore.focus();
    }
}

shelfBackup.addEventListener("click", createShelfBackup);
shelfRestore.addEventListener("click", () => {
    shelfRestoreFile.value = "";
    shelfRestoreFile.click();
});
shelfRestoreFile.addEventListener("change", () => restoreShelfFile(shelfRestoreFile.files[0]));
renderShelf();

// The cover a card is showing goes with it to the book page, so one book shows one cover on every screen.
function handOffCover(url, img) {
    try {
        if (!url || !img || !img.complete || !(img.naturalWidth > 0)) return;
        const params = new URL(url, window.location.origin).searchParams;
        const id = [params.get("title"), params.get("author"), params.get("publisher")].map(v => String(v || "").trim()).join("|");
        sessionStorage.setItem("soulib.coverHandoff", JSON.stringify({id, src: img.currentSrc || img.src}));
    } catch (err) { /* private mode: the book page picks its own cover */ }
}

document.addEventListener("click", event => {
    const link = event.target.closest && event.target.closest(".shelf-item-link");
    if (link) handOffCover(link.getAttribute("href"), link.querySelector(".shelf-item-cover img"));
}, true);
