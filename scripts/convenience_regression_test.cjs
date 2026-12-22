/* Offline tests of the shipped preference and shelf backup code. No network. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');
// Static files live in public/static; templates stay in web/.
const source = name => fs.readFileSync(path.join(__dirname, name.startsWith('static/') ? '../public/' : '../web/', name), 'utf8');
const shelfSource = source('static/js/shelf_storage.js');
const preferenceSource = source('static/js/library_preferences.js');
const searchSource = source('static/js/search.js');
const shelfUiSource = source('static/js/my_shelf.js');
const STORAGE_KEY = 'soulib.myShelf.v1';
const PREF_KEY = 'soulib.libraryPreferences.v1';

function environment() {
    const values = new Map(), listeners = new Map();
    const io = {reads: 0, writes: 0, network: 0, analytics: 0, blocked: false, quota: false};
    const localStorage = {
        getItem(key) { io.reads++; if (io.blocked) throw Error('blocked'); return values.get(key) ?? null; },
        setItem(key, value) { if (io.blocked || io.quota) throw Error('quota'); io.writes++; values.set(key, String(value)); },
        removeItem(key) { if (io.blocked) throw Error('blocked'); io.writes++; values.delete(key); },
    };
    const window = {crypto: webcrypto,
        addEventListener(name, callback) { if (!listeners.has(name)) listeners.set(name, []); listeners.get(name).push(callback); },
        removeEventListener(name, callback) { listeners.set(name, (listeners.get(name) || []).filter(item => item !== callback)); },
        dispatchEvent(event) { (listeners.get(event.type) || []).forEach(callback => callback(event)); },
        // Notice-box button taps are the one event these flows may send (action name only).
        SoulibAnalytics: {track(name, params) {
            if (name === 'notice_action_click') { (io.notices = io.notices || []).push(params.action); return; }
            io.analytics++;
        }},
    };
    const context = vm.createContext({window, localStorage, console, URL, URLSearchParams, TextEncoder, Uint8Array,
        CustomEvent: class {constructor(type, options) {this.type = type; this.detail = options?.detail;}},
        fetch() { io.network++; throw Error('network forbidden'); }, setTimeout});
    vm.runInContext(preferenceSource + '\n' + source('static/js/library_status.js') + '\n' + shelfSource, context);
    window.SoulibLibraryPreferences.configure([{code: 'mapo', name: '마포'}, {code: 'songpa_owned', name: '송파'}, {code: 'songpa_subs', name: '송파'}]);
    return {values, io, localStorage, window, context, shelf: window.SoulibShelf, prefs: window.SoulibLibraryPreferences};
}
const plain = value => JSON.parse(JSON.stringify(value));

function fakeElement() {
    return {hidden: true, value: '', checked: false, textContent: '', innerHTML: '', style: {}, dataset: {}, listeners: {},
        classList: {add() {}, remove() {}, toggle() {}},
        addEventListener(name, callback) { this.listeners[name] = callback; },
        querySelectorAll() { return []; },
        setAttribute() {}, removeAttribute() {}, focus() {},
        insertAdjacentHTML(position, html) { this.innerHTML += html; },
        replaceChildren(...children) { this.textContent = children.map(child => child.textContent).join(''); }};
}

function searchPage(env, query = '') {
    const elements = new Map(), ready = [];
    const get = id => { if (!elements.has(id)) elements.set(id, fakeElement()); return elements.get(id); };
    const document = {getElementById: get, querySelector: selector => selector === '.search-page' ? get('page') : null,
        createTextNode: value => ({textContent: value}), createElement: () => fakeElement(),
        querySelectorAll: () => [], addEventListener(name, callback) { if (name === 'DOMContentLoaded') ready.push(callback); }};
    env.window.location = new URL('https://www.soulib.kr/search' + query);
    env.window.history = {replaceState(state, title, url) { env.lastUrl = url; }};
    env.context.document = document;
    env.context.LIB_URLS = {};
    vm.runInContext(searchSource + '\nfetchSearch = function() {}; applyFilters = function() {};', env.context);
    ready.forEach(callback => callback());
    return {get, run: code => vm.runInContext(code, env.context)};
}

function copyFunction(text, name) {
    let start = text.indexOf(`function ${name}(`);
    assert(start >= 0, name);
    if (text.slice(start - 6, start) === 'async ') start -= 6;
    const body = text.slice(start).match(/\)\s*\{/);
    let end = start + body.index + body[0].indexOf('{'), depth = 1;
    while (depth && ++end < text.length) {
        if (text[end] === '{') depth++;
        else if (text[end] === '}') depth--;
    }
    return text.slice(start, end + 1);
}

async function main() {
    // mylib-spec (12-17): the filter's libraries are this search only (codes in the
    // address, never remembered); 내 도서관 is set in its own sheet and never narrows a search.
    const env = environment(), {prefs} = env;
    assert.deepEqual(plain(prefs.selection(new URLSearchParams())), []);
    const page = searchPage(env);
    page.run('openFilterSheet("library")');
    assert.match(page.get('sheet-options').innerHTML, /마포/);
    assert.match(page.get('sheet-options').innerHTML, /value="songpa_owned"/);
    assert.doesNotMatch(page.get('sheet-options').innerHTML, /기억/);
    page.run('tempSelectedLibraries.add("mapo"); closeSheet();');
    assert.equal(page.run('selectedLibraries.size'), 0, 'cancel keeps the filter as it was');
    page.run('openFilterSheet("library"); tempSelectedLibraries.add("mapo"); applySheet();');
    assert.equal(env.values.has(PREF_KEY), false, 'a filter choice is never saved');
    assert.match(env.lastUrl, /libraries=mapo$/, 'the address carries the code');
    assert.equal(page.get('library-scope').hidden, false);
    assert.equal(page.get('library-scope-label').textContent, '고른 도서관 1곳에서 찾은 결과');
    assert.equal(page.get('status').textContent, '', 'initial filter confirmation is not a zero-result search');
    assert.equal(page.get('search-feedback').hidden, true);
    assert.equal(page.get('search-empty-state').hidden, false);
    page.get('library-scope-all').listeners.click();
    assert.match(env.lastUrl, /libraries=$/);
    prefs.save(['송파'], true);
    assert.deepEqual(plain(prefs.selection(new URLSearchParams('libraries='))), []);
    assert.deepEqual(plain(prefs.selection(new URLSearchParams('libraries=mapo'))), ['mapo']);
    // An older address with a name means every library of that name (송파 소장 and 구독).
    assert.deepEqual(plain(prefs.selection(new URLSearchParams('libraries=송파'))), ['songpa_owned', 'songpa_subs']);
    assert.deepEqual(plain(prefs.selection(new URLSearchParams('libraries=mapo,없는곳'))), ['mapo', '없는곳']);
    // My libraries are shown, not searched: with a saved list a plain search still covers all libraries.
    assert.deepEqual(plain(prefs.selection(new URLSearchParams())), [], 'saved list is not the search scope');
    {
        const scoped = environment();
        scoped.prefs.save(['송파'], true);
        const scopedPage = searchPage(scoped, '?q=x');
        assert.equal(scopedPage.run('selectedLibraries.size'), 0, 'search page starts with every library');
        assert.deepEqual(plain(scoped.prefs.names()), ['송파'], 'saved list is still read for display');
    }
    assert.equal(JSON.parse(env.values.get(PREF_KEY)).libraries.length, 2, 'one named institution includes owned/subscription codes');
    const reloaded = environment();
    reloaded.values.set(PREF_KEY, env.values.get(PREF_KEY));
    const reloadPage = searchPage(reloaded, '?libraries=송파');
    assert.equal(reloadPage.get('library-scope').hidden, false, 'explicit URL and reload retain visible scope');
    assert.equal(reloadPage.get('library-scope-label').textContent, '고른 도서관 2곳에서 찾은 결과', 'counted by library: 송파 소장 + 구독');
    // A shared link's libraries never touch the saved list (2-4).
    const linked = environment();
    linked.prefs.save(['마포'], true);
    const savedBefore = linked.values.get(PREF_KEY);
    const linkPage = searchPage(linked, '?libraries=songpa_owned');
    linkPage.run('openFilterSheet("library"); tempSelectedLibraries.add("mapo"); applySheet();');
    assert.equal(linked.values.get(PREF_KEY), savedBefore, 'changing a linked filter keeps the saved list');
    assert.match(linked.lastUrl, /libraries=songpa_owned%2Cmapo$/);
    const blocked = environment(); blocked.io.blocked = true;
    assert.equal(blocked.prefs.save(['마포'], true), false);
    assert.deepEqual(plain(blocked.prefs.selection(new URLSearchParams())), []);
    {
        // 저장소가 막힌 브라우저: no 내 도서관 row, no error.
        const blockedPage = searchPage(blocked);
        assert.equal(blockedPage.get('my-library-row').hidden, true);
    }
    {
        // 내 도서관 sheet: starts from the saved list; 저장 replaces it, 취소/닫기 change nothing, empty 저장 clears it.
        const mine = environment();
        mine.prefs.configure([{code: 'gangbuk', name: '강북', kind: 'owned'}, {code: 'gangbuk_subs', name: '강북', kind: 'subs'},
            {code: 'mapo', name: '마포', kind: 'owned'}, {code: 'nowon', name: '노원', kind: 'owned'}]);
        const sent = [];
        mine.window.SoulibAnalytics = {track: (name, params) => sent.push([name, plain(params)])};
        assert.deepEqual(plain(mine.prefs.rows()), [{name: '강북', owned: 'gangbuk', subs: 'gangbuk_subs'},
            {name: '노원', owned: 'nowon', subs: ''}, {name: '마포', owned: 'mapo', subs: ''}], 'one row per place, 가나다순');
        // Saved on the 노원 guide page: the row reads "내 도서관 노원 · 바꾸기", the search stays whole.
        mine.prefs.add(['nowon']);
        const minePage = searchPage(mine);
        assert.equal(minePage.get('my-library-row').hidden, false);
        assert.equal(minePage.get('my-library-label').textContent, '내 도서관 노원');
        assert.equal(minePage.get('my-library-edit').textContent, '바꾸기');
        assert.equal(minePage.run('selectedLibraries.size'), 0);
        minePage.get('my-library-edit').listeners.click();
        assert.equal(minePage.run('currentSheet'), 'mylib');
        assert.equal(minePage.get('sheet-title').textContent, '내 도서관');
        assert.equal(minePage.get('sheet-confirm').textContent, '저장');
        assert.equal(minePage.get('sheet-note').hidden, false);
        assert.deepEqual(plain(minePage.run('[...tempMyLibraries]')), ['nowon'], '노원 checked');
        assert.match(minePage.get('sheet-options').innerHTML, /aria-label="강북 구독"/);
        assert.match(minePage.get('sheet-options').innerHTML, /소장<small>빌려서 읽기<\/small>.*구독<small>바로 읽기<\/small>/);
        minePage.run('tempMyLibraries.add("gangbuk_subs"); closeSheet();');
        assert.deepEqual(plain(mine.prefs.read()), [{code: 'nowon', name: '노원'}], '닫기 changes nothing');
        minePage.get('my-library-edit').listeners.click();
        minePage.run('tempMyLibraries.add("gangbuk_subs"); tempMyLibraries.add("mapo"); applySheet();');
        assert.deepEqual(plain(mine.prefs.read()).map(item => item.code).sort(), ['gangbuk_subs', 'mapo', 'nowon']);
        assert.deepEqual(Object.keys(JSON.parse(mine.values.get(PREF_KEY)).libraries[0]).sort(), ['code', 'name'], 'stored entries stay {code, name}');
        assert.equal(minePage.run('currentSheet'), null, 'the sheet closes');
        assert.equal(minePage.get('my-library-label').textContent, '내 도서관 강북·노원·마포');
        assert.deepEqual(sent.at(-1), ['my_library_save', {source: 'search_row', action: 'set', count: 3}]);
        assert.equal(mine.io.network, 0, 'saving does not search again');
        minePage.get('my-library-edit').listeners.click();
        minePage.run('tempMyLibraries.clear(); applySheet();');
        assert.equal(mine.values.has(PREF_KEY), false, 'empty 저장 clears the list');
        assert.equal(minePage.get('my-library-label').textContent, '내 도서관을 정하면 대출 상태가 먼저 표시돼요', 'says what it is for');
        assert.equal(minePage.get('my-library-edit').textContent, '정하기');
        // Saved names read 가나다순, whatever order they were saved in.
        mine.values.set(PREF_KEY, JSON.stringify({version: 1, libraries: [{code: 'nowon', name: '노원'}, {code: 'mapo', name: '마포'}, {code: 'gangbuk', name: '강북'}]}));
        minePage.run('updateMyLibraryRow()');
        assert.equal(minePage.get('my-library-label').textContent, '내 도서관 강북·노원·마포');
        assert.equal(minePage.get('my-library-edit').textContent, '바꾸기');
        assert.deepEqual(sent.at(-1), ['my_library_save', {source: 'search_row', action: 'set', count: 0}]);
        // 12-18 CEO: one library is one place. '강북 구독' saved marks 강북 소장 too; another library never.
        mine.prefs.replace(['gangbuk_subs']);
        const detailCard = (code, name) => ({dataset: {libraryCode: code, libraryName: name}, querySelector: () => null});
        assert.equal(mine.prefs.matches(detailCard('gangbuk', '강북')), true);
        assert.equal(mine.prefs.matches(detailCard('gangbuk_subs', '강북')), true);
        assert.equal(mine.prefs.matches(detailCard('gangseo', '강서')), false);
        mine.values.set(PREF_KEY, JSON.stringify({version: 1, libraries: [{code: 'seodaemun_owned', name: '서대문'}]}));
        assert.equal(mine.prefs.matches(detailCard('seodaemun_subs', '서대문')), true);
        assert.equal(mine.prefs.matches(detailCard('seodaemun_sam', '서대문 sam')), false, 'a separate library with a similar code stays apart');
        assert.equal(mine.prefs.placeOf('gangdong_owned'), 'gangdong');
        // 12-21: two places left the service. A list saved with them reads on without them.
        mine.values.set(PREF_KEY, JSON.stringify({version: 1, libraries: [{code: 'songpa_bookmuseum', name: '송파 책박물관'}, {code: 'mapo', name: '마포'}, {code: '', name: '서대문 sam'}]}));
        assert.deepEqual(plain(mine.prefs.names()), ['마포']);
        assert.deepEqual(plain(mine.prefs.savedCodes()), ['mapo']);
        mine.values.set(PREF_KEY, JSON.stringify({version: 1, libraries: [{code: 'seodaemun_sam', name: '서대문 sam'}]}));
        minePage.run('updateMyLibraryRow()');
        assert.equal(minePage.get('my-library-edit').textContent, '정하기', 'only a removed place saved: the row asks again');
        assert.deepEqual(plain(mine.prefs.selection(new URLSearchParams('libraries=songpa_bookmuseum'))), [], 'an old link searches everywhere');
        assert.deepEqual(plain(mine.prefs.selection(new URLSearchParams('libraries=seodaemun_sam,mapo'))), ['mapo']);
        mine.values.set(PREF_KEY, JSON.stringify({version: 1, libraries: [{code: '', name: '강북'}]}));
        assert.equal(mine.prefs.matches(detailCard('gangbuk', '강북')), true, 'an old name-only entry matches by name');
        assert.deepEqual(plain(mine.prefs.savedCodes()), ['gangbuk', 'gangbuk_subs'], 'and checks both boxes in the sheet');
    }

    // Execute the actual detail comparator. Preferred cards retain provider groups.
    const card = (name, code, order, reserved = 0) => ({dataset: {libraryName: name, libraryCode: code, statusOrder: String(order), reserved: String(reserved)}, querySelector: () => ({textContent: name})});
    const cards = [card('마포', 'mapo', 0), card('송파', 'songpa_owned', 2), card('송파', 'songpa_subs', 0)];
    const group = {querySelectorAll: () => cards.slice(), closest: () => null, appendChild(item) { cards.splice(cards.indexOf(item), 1); cards.push(item); }};
    env.context.group = group;
    vm.runInContext(['cardName', 'compareStatus', 'sortGroup'].map(name => copyFunction(source('templates/live_book.html'), name)).join('\n') + '\nsortGroup(group);', env.context);
    assert.deepEqual(cards.map(item => item.dataset.libraryCode), ['songpa_subs', 'songpa_owned', 'mapo']);
    prefs.save(['마포'], true);
    vm.runInContext('sortGroup(group)', env.context);
    assert.equal(cards[0].dataset.libraryCode, 'mapo', 'sorting rereads changed memory');
    assert.equal(cards.length, 3, 'other institutions are never hidden');

    const original = environment();
    original.shelf.add({title: '첫 책', author: '저자', publisher: '출판사', image_url: 'https://example.com/cover.jpg', counts: {total: 2}});
    const second = original.shelf.createList('다른 서재', '설명');
    original.shelf.add({title: '둘째 책', author: '다른 저자'}, second.id);
    const dated = original.shelf.loadState();
    dated.lists[0].created_at = '2025-01-02T03:04:05.000Z';
    dated.lists[0].updated_at = '2025-02-03T04:05:06.000Z';
    const firstKey = dated.lists[0].book_keys[0];
    dated.books[firstKey].added_at = '2025-01-02T03:04:05.000Z';
    dated.books[firstKey].updated_at = '2025-02-03T04:05:06.000Z';
    original.shelf.saveState(dated);
    const text = original.shelf.createBackup(), backup = JSON.parse(text);
    assert.equal(backup.state.lists.length, 2);
    assert.equal(Object.keys(backup.state.books).length, 2);
    assert.equal(backup.state.lists[0].created_at, dated.lists[0].created_at);
    assert.equal(backup.state.books[firstKey].updated_at, dated.books[firstKey].updated_at);
    const target = environment();
    target.shelf.add({title: '첫 책', author: '저자', publisher: '출판사', image_url: 'https://example.com/existing.jpg', counts: {total: 9}});
    const beforeBook = plain(target.shelf.loadState().books[firstKey]);
    const plan = await target.shelf.prepareRestore(text);
    assert.equal(plan.listCount, 2); assert.equal(plan.bookCount, 2);
    const beforeRestoreWrites = target.io.writes;
    const imported = target.shelf.restoreBackup(plan);
    assert.equal(imported.listCount, 2);
    assert.equal(target.io.writes, beforeRestoreWrites + 1, 'one atomic localStorage write');
    const restored = target.shelf.loadState();
    assert.equal(restored.lists.length, 3);
    assert.equal(restored.lists[1].name, '기본 서재 (복원)');
    assert.notEqual(restored.lists[1].id, backup.state.lists[0].id);
    assert.equal(restored.lists[1].created_at, backup.state.lists[0].created_at);
    assert.equal(restored.lists[1].updated_at, backup.state.lists[0].updated_at);
    assert.deepEqual(plain(restored.books[firstKey]), beforeBook, 'existing same-key metadata is preserved');
    const identical = target.values.get(STORAGE_KEY), writeCount = target.io.writes;
    const repeatPlan = await target.shelf.prepareRestore(text);
    assert.equal(repeatPlan.duplicate, true);
    assert.equal(target.shelf.restoreBackup(repeatPlan).status, 'duplicate');
    assert.equal(target.values.get(STORAGE_KEY), identical); assert.equal(target.io.writes, writeCount);
    const roundtrip = environment();
    roundtrip.shelf.restoreBackup(await roundtrip.shelf.prepareRestore(target.shelf.createBackup()));
    assert.equal(roundtrip.shelf.listAll().length, 4, 'all restored lists can be backed up again');

    for (const mutate of [
        file => { file.version = 99; }, file => { file.format = 'other'; },
        file => { file.state.lists[0].book_keys.push('missing'); },
        file => { file.state.lists.push(file.state.lists[0]); },
        file => { file.state.lists[0].book_keys.push(file.state.lists[0].book_keys[0]); },
        file => { file.state.lists[0].created_at = 'yesterday'; },
        file => { file.state.books[firstKey].updated_at = 'bad-date'; },
        file => { file.state.books[firstKey].title = 'x'.repeat(501); },
        file => { file.state.books[firstKey].counts.total = -1; },
    ]) {
        const invalid = JSON.parse(text); mutate(invalid);
        await assert.rejects(target.shelf.prepareRestore(JSON.stringify(invalid)));
        assert.equal(target.values.get(STORAGE_KEY), identical);
    }
    for (const invalid of ['{bad', text.replace('"format":', '"__proto__": {"polluted": true}, "format":'), ' '.repeat(5 * 1024 * 1024 + 1)]) {
        await assert.rejects(target.shelf.prepareRestore(invalid));
        assert.equal(target.values.get(STORAGE_KEY), identical);
    }
    assert.equal({}.polluted, undefined);
    const quota = environment(), quotaBefore = quota.values.get(STORAGE_KEY);
    const quotaPlan = await quota.shelf.prepareRestore(text); quota.io.quota = true;
    assert.throws(() => quota.shelf.restoreBackup(quotaPlan), /backup_save_failed/);
    assert.equal(quota.values.get(STORAGE_KEY), quotaBefore);
    const corrupt = environment(); corrupt.values.set(STORAGE_KEY, '{broken');
    assert.throws(() => corrupt.shelf.createBackup(), /backup_save_failed/);
    assert.equal(corrupt.values.get(STORAGE_KEY), '{broken');
    const dangling = environment();
    const brokenState = JSON.parse(original.values.get(STORAGE_KEY));
    brokenState.lists[0].book_keys.push('missing:old-reference');
    dangling.values.set(STORAGE_KEY, JSON.stringify(brokenState));
    const brokenOriginal = dangling.values.get(STORAGE_KEY);
    assert.throws(() => dangling.shelf.createBackup(), /backup_save_failed/);
    await assert.rejects(dangling.shelf.prepareRestore(text), /backup_save_failed/);
    assert.equal(dangling.values.get(STORAGE_KEY), brokenOriginal, 'dangling existing references never normalize away during import/export');
    assert.equal(dangling.io.writes, 0);
    blocked.io.blocked = true;
    assert.throws(() => blocked.shelf.createBackup(), /backup_save_failed/);

    const unsafe = JSON.parse(text);
    unsafe.state.books[firstKey].live_detail_url = 'javascript:alert(1)';
    unsafe.state.books[firstKey].image_url = 'javascript:alert(1)';
    unsafe.state.books[firstKey].image_candidates = [{url: 'data:text/html,<script>alert(1)</script>'}];
    const safe = environment(); safe.shelf.restoreBackup(await safe.shelf.prepareRestore(JSON.stringify(unsafe)));
    const safeBook = safe.shelf.loadState().books[firstKey];
    assert.match(safeBook.live_detail_url, /^\/live_book\?/);
    assert.equal(safeBook.image_url, ''); assert.equal(safeBook.image_candidates.length, 0);

    // 3-2: sharing over 200 books asks first and says how many were shared.
    const share = environment();
    const shareList = share.shelf.listAll()[0].id;
    for (let i = 0; i < 203; i++) share.shelf.add({title: `공유 책 ${i}`, author: '저자'}, shareList);
    const shareEls = {shelfShare: fakeElement(), shelfShareStatus: fakeElement(), shelfSharePanel: fakeElement(), shelfShareUrl: fakeElement(), shelfCopyShare: fakeElement()};
    const sent = [], prompts = [];
    Object.assign(share.context, shareEls, {shelf: share.shelf, activeListId: shareList,
        copyShareUrl: async () => { shareEls.shelfShareStatus.textContent = '링크를 복사했어요.'; },
        fetch: async (url, options) => {
            const body = JSON.parse(options.body); sent.push(body.books.length);
            return {ok: true, json: async () => ({url: 'https://www.soulib.kr/shelf/x', shelf: {books: body.books.slice(0, 200)}})};
        }});
    share.window.confirm = prompt => { prompts.push(prompt); return false; };
    vm.runInContext(copyFunction(shelfUiSource, 'showShareLink') + '\n' + copyFunction(shelfUiSource, 'shareOverflowPrompt') + '\n' + copyFunction(shelfUiSource, 'shareActiveList'), share.context);
    await vm.runInContext('shareActiveList()', share.context);
    assert.deepEqual(prompts, ['공유는 200권까지 돼요. 목록 아래쪽 3권은 빠져요. 공유할까요?']);
    assert.equal(sent.length, 0, 'cancel sends nothing');
    share.window.confirm = () => true;
    await vm.runInContext('shareActiveList()', share.context);
    assert.deepEqual(sent, [200]);
    assert.equal(shareEls.shelfShareStatus.textContent, '링크를 복사했어요. 203권 중 200권이 담겼어요.');
    assert.equal(vm.runInContext('shareOverflowPrompt(200)', share.context), '', 'exactly 200 shares without asking');
    assert.equal(shareEls.shelfShareUrl.hidden, false, 'a made link shows its box');
    assert.equal(shareEls.shelfCopyShare.hidden, false, 'a made link shows its copy button');
    console.log('shared shelf 200 limit: ok');

    // A failed share shows only the message: no empty link box, no copy button.
    for (const reply of [{ok: false, json: async () => ({error: 'share_failed'})}, {ok: true, json: async () => ({shelf: {books: []}})}]) {
        share.context.fetch = async () => reply;
        await vm.runInContext('shareActiveList()', share.context);
        assert.equal(shareEls.shelfShareStatus.textContent, '공유 링크를 만들지 못했어요. 다시 시도해 주세요.');
        assert.equal(shareEls.shelfShareUrl.hidden, true, 'failed share hides the link box');
        assert.equal(shareEls.shelfCopyShare.hidden, true, 'failed share hides the copy button');
        assert.equal(shareEls.shelfShareUrl.value, '');
    }
    console.log('shared shelf failure hides link: ok');

    // 3-1 follow-up: copying a shared shelf never claims success after a storage failure.
    const sharedSource = source('static/js/shared_shelf.js');
    const copyCase = (allowedWrites) => {
        const target = environment();
        const status = fakeElement();
        const realSet = target.localStorage.setItem;
        let writes = 0;
        target.localStorage.setItem = function (key, value) {
            if (key === STORAGE_KEY && ++writes > allowedWrites) throw Error('quota');
            return realSet.call(this, key, value);
        };
        Object.assign(target.context, {shelf: target.shelf, sharedCopyStatus: status,
            sharedShelf: {title: '받은 서재', books: [{title: '책 1', author: '가'}, {title: '책 2', author: '나'}, {title: '책 3', author: '다'}]}});
        vm.runInContext(sharedSource.match(/const COPY_FAILED = [^\n]+/)[0].replace('const ', 'var ') + '\n' + copyFunction(sharedSource, 'copySharedListToShelf'), target.context);
        vm.runInContext('copySharedListToShelf()', target.context);
        return status.textContent;
    };
    assert.equal(copyCase(0), '복사하지 못했어요. 브라우저 저장 공간을 확인해 주세요.', 'no shelf could be created');
    assert.equal(copyCase(1), '복사하지 못했어요. 브라우저 저장 공간을 확인해 주세요.', 'shelf made but no book saved');
    assert.equal(copyCase(3), '3권 중 2권만 복사했어요. 브라우저 저장 공간을 확인해 주세요.');
    assert.equal(copyCase(99), "'받은 서재' 서재에 복사했어요.");
    console.log('shared shelf copy failure: ok');

    // Run the actual file handler: cancel and quota failure cannot modify a shelf.
    const ui = environment(), uiElements = {shelfRestore: fakeElement(), shelfBackupStatus: fakeElement(), shelfRestoreFile: fakeElement()};
    let restoreFocusCount = 0;
    uiElements.shelfRestore.focus = () => { restoreFocusCount++; };
    Object.assign(ui.context, uiElements, {shelf: ui.shelf});
    ui.window.confirm = () => false;
    vm.runInContext(copyFunction(shelfUiSource, 'restoreShelfFile'), ui.context);
    const file = {size: Buffer.byteLength(text), text: async () => text};
    ui.context.file = file;
    const untouched = ui.values.get(STORAGE_KEY);
    await vm.runInContext('restoreShelfFile(file)', ui.context);
    assert.equal(ui.values.get(STORAGE_KEY), untouched); assert.equal(ui.io.writes, 0);
    assert.equal(restoreFocusCount, 1, 'cancel returns focus to the restore trigger');
    ui.window.confirm = prompt => { assert.match(prompt, /既存|既|기존 서재는 그대로 남아요/); return true; };
    ui.io.quota = true;
    await vm.runInContext('restoreShelfFile(file)', ui.context);
    assert.equal(ui.values.get(STORAGE_KEY), untouched);
    assert.equal(uiElements.shelfBackupStatus.textContent, '서재를 저장하지 못했어요. 기존 서재는 그대로예요.');
    assert.equal(restoreFocusCount, 2, 'save failure returns focus to the restore trigger');
    ui.io.quota = false;
    await vm.runInContext('restoreShelfFile(file)', ui.context);
    assert.equal(restoreFocusCount, 3, 'successful restore returns focus to the trigger');
    assert.equal(uiElements.shelfBackupStatus.textContent, '서재 2개를 추가했어요.');
    await vm.runInContext('restoreShelfFile(file)', ui.context);
    assert.equal(restoreFocusCount, 4, 'duplicate restore returns focus to the trigger');
    assert.equal(uiElements.shelfBackupStatus.textContent, '이미 가져온 서재예요.');

    const reports = source('templates/reports.html');
    const reportBranch = reports.slice(reports.indexOf('.then(async (res)'), reports.indexOf('.catch(() =>'));
    assert(!reportBranch.includes('!res.ok || data.unavailable'));
    const accept = reportBranch.match(/\.then\(async \(res\) => \{([\s\S]*?)\}\)/)[1];
    const receive = vm.runInNewContext(`(async function(res) {${accept}})`);
    const incomplete = {html: '<div>확인된 신고</div><div>확인 지연</div>', unavailable: true};
    assert.equal(await receive({ok: false, json: async () => incomplete}), incomplete);
    await assert.rejects(receive({ok: false, json: async () => ({})}));
    for (const item of [env, reloaded, blocked, original, target, roundtrip, quota, corrupt, dangling, safe, ui]) {
        assert.equal(item.io.network, 0); assert.equal(item.io.analytics, 0);
    }
    console.log('convenience_regression_test: ok (preferences, URL precedence, cancellation, detail ordering, all-shelf backup, strict import, atomic preservation, duplicates, quota, safe links, partial reports, zero network/analytics)');
}

// 2026-12-08: shelf keeps per-library identifiers for later loan-status checks.
{
    const env = environment();
    const book = {title: '검증 도서', author: '홍길동', publisher: '검증출판',
        libraries: [{code: 'mapo', platform_code: 'Kyobo_New', brcd: 'B1', ctts_dvsn_code: '001', homepage_url: 'x'}]};
    const listId = env.shelf.listAll()[0].id;
    const saved = env.shelf.add(book, listId);
    assert.deepEqual(plain(saved.libraries), [{code: 'mapo', platform_code: 'Kyobo_New', brcd: 'B1', ctts_dvsn_code: '001'}]);
    const again = env.shelf.add({title: '검증 도서', author: '홍길동', publisher: '검증출판'}, listId);
    assert.equal(again.libraries.length, 1, 're-adding without libraries keeps the saved ones');
    const backup = JSON.parse(env.shelf.createBackup().content || env.shelf.createBackup());
    assert(!JSON.stringify(backup).includes('B1'), 'backups stay minimal');
    // Large shelves: identifiers never count toward backup limits.
    const big = environment();
    const bigList = big.shelf.listAll()[0].id;
    const many = Array.from({length: 40}, (_, i) => ({code: `lib${i}`, platform_code: 'YES24', goods_id: `${'9'.repeat(60)}${i}`, short: '도서관'}));
    for (let i = 0; i < 560; i++) big.shelf.add({title: `대형 서재 ${i}`, author: '저자', publisher: '출판', libraries: many}, bigList);
    const bigBackup = big.shelf.createBackup();
    assert(!String(bigBackup.content || bigBackup).includes('goods_id'), 'large backup excludes identifiers');
    // Stored identifiers survive a page without the status helper.
    const stored = JSON.parse(big.values.get(STORAGE_KEY));
    const firstKey = Object.keys(stored.books)[0];
    assert.equal(stored.books[firstKey].libraries.length, 40);
    const noHelper = environment();
    noHelper.values.set(STORAGE_KEY, JSON.stringify(stored));
    delete noHelper.window.SoulibLibraryStatus;
    noHelper.shelf.add({title: '새 책', author: '저자', publisher: '출판'}, noHelper.shelf.listAll()[0].id);
    assert.equal(JSON.parse(noHelper.values.get(STORAGE_KEY)).books[firstKey].libraries.length, 40);
    console.log('shelf library identifiers: ok');

    // 3-1: a failed save in the shelf picker never stays checked and says so.
    const pickerEnv = environment();
    const pickerEls = new Map();
    const pickerGet = id => { if (!pickerEls.has(id)) pickerEls.set(id, Object.assign(fakeElement(), {contains: () => false})); return pickerEls.get(id); };
    let sheetBuilt = false;
    pickerEnv.context.document = {getElementById: id => (id === 'shelf-picker-sheet' && !sheetBuilt ? null : pickerGet(id)),
        querySelector: () => pickerGet('close'), activeElement: null,
        body: {insertAdjacentHTML() { sheetBuilt = true; }, classList: {add() {}, remove() {}}}};
    vm.runInContext(source('static/js/shelf_picker.js'), pickerEnv.context);
    const picker = pickerEnv.window.SoulibShelfPicker;
    const pickBook = {title: '저장 시험 책', author: '저자', publisher: '출판'};
    const firstList = pickerEnv.shelf.listAll()[0].id;
    const toggle = checked => pickerGet('shelf-picker-lists').listeners.change({target: {closest: () => ({value: firstList, checked})}});
    picker.open(pickBook);
    const status = pickerGet('shelf-picker-status');
    assert.equal(status.hidden, true, 'no message when the sheet opens');
    pickerEnv.io.quota = true;
    toggle(true);
    assert.equal(pickerEnv.shelf.has(pickerEnv.shelf.keyFor(pickBook)), false);
    assert.doesNotMatch(pickerGet('shelf-picker-lists').innerHTML, /checked/, 'failed save is shown unchecked');
    assert.equal(status.hidden, false);
    assert.equal(status.textContent, '저장하지 못했어요. 브라우저 저장 공간을 확인해 주세요.');
    const nameInput = pickerGet('shelf-picker-new-name'); nameInput.value = '새 서재';
    pickerGet('shelf-picker-form').listeners.submit({preventDefault() {}});
    assert.equal(nameInput.value, '새 서재', 'typed name stays after a failed create');
    assert.equal(pickerEnv.shelf.listAll().length, 1);
    assert.equal(status.hidden, false);
    pickerEnv.io.quota = false;
    toggle(true);
    assert.equal(pickerEnv.shelf.has(pickerEnv.shelf.keyFor(pickBook), firstList), true);
    assert.match(pickerGet('shelf-picker-lists').innerHTML, /checked/);
    assert.equal(status.hidden, true, 'success clears the message');
    pickerEnv.io.blocked = true;
    toggle(false);
    pickerEnv.io.blocked = false;
    assert.equal(pickerEnv.shelf.has(pickerEnv.shelf.keyFor(pickBook), firstList), true, 'failed removal keeps the book');
    assert.equal(status.hidden, false);
    picker.open(pickBook);
    assert.equal(status.hidden, true, 'reopening clears an old message');
    console.log('shelf picker save failure: ok');
}

main().catch(error => { console.error(error); process.exitCode = 1; });

// 2026-12-17 guide page '내 도서관으로 저장': adds to the saved list (never replaces it),
// '빼기' takes out only this page's codes, same storage and entries as the search sheet.
{
    const env = environment();
    const prefs = env.prefs;
    prefs.configure([{code: 'gangnam', name: '강남'}, {code: 'nowon', name: '노원'},
        {code: 'seodaemun_owned', name: '서대문'}, {code: 'seodaemun_subs', name: '서대문'}]);
    const stored = () => plain(JSON.parse(env.values.get(PREF_KEY) || 'null'));
    prefs.save(['강남'], true);
    assert.equal(prefs.add(['nowon']), true);
    assert.deepEqual(stored(), {version: 1, libraries: [{code: 'gangnam', name: '강남'}, {code: 'nowon', name: '노원'}]}, '강남 stays');
    assert.equal(prefs.hasAll(['nowon']), true);
    prefs.add(['nowon']);
    assert.equal(stored().libraries.length, 2, 'saving twice adds nothing');
    prefs.add(['seodaemun_owned', 'seodaemun_subs']);
    assert.deepEqual(stored().libraries.map(item => item.code), ['gangnam', 'nowon', 'seodaemun_owned', 'seodaemun_subs'], 'both 서대문 codes');
    assert.deepEqual(plain(prefs.names()), ['강남', '노원', '서대문']);
    prefs.remove(['nowon']);
    assert.deepEqual(stored().libraries.map(item => item.code), ['gangnam', 'seodaemun_owned', 'seodaemun_subs'], '빼기 removes only 노원');
    for (let i = 0; i < 3; i += 1) { prefs.add(['nowon']); prefs.remove(['nowon']); }
    assert.deepEqual(stored().libraries.map(item => item.code), ['gangnam', 'seodaemun_owned', 'seodaemun_subs'], 'save/remove loops keep the rest');
    prefs.remove(['gangnam', 'seodaemun_owned', 'seodaemun_subs']);
    assert.equal(env.values.has(PREF_KEY), false, 'an empty list removes the key, as save() does');
    // A name-only entry from an older save counts as saved and is removed by name.
    env.values.set(PREF_KEY, JSON.stringify({version: 1, libraries: [{code: '', name: '노원'}, {code: 'gangnam', name: '강남'}]}));
    assert.equal(prefs.hasAll(['nowon']), true);
    prefs.remove(['nowon']);
    assert.deepEqual(stored().libraries, [{code: 'gangnam', name: '강남'}]);
    assert.equal(prefs.storable(), true);
    env.io.blocked = true;
    assert.equal(prefs.storable(), false, 'private mode: no button');
    assert.equal(prefs.add(['nowon']), false);
    env.io.blocked = false;

    // The page's button: draws, saves with the one-line note, removes. Events carry only source/library/action.
    function el(tag) {
        const node = {tagName: tag, className: '', type: '', textContent: '', dataset: {}, children: [], listeners: {}, attrs: {},
            classList: {add(name) { node.className += ` ${name}`; }},
            set innerHTML(html) { node._html = html; node.textContent = html.replace(/<[^>]+>/g, ''); },
            get innerHTML() { return node._html || ''; },
            append(...items) { node.children.push(...items); },
            replaceChildren(...items) { node.children = items; },
            remove() { node.removed = true; },
            setAttribute(name, value) { node.attrs[name] = value; },
            addEventListener(name, callback) { node.listeners[name] = callback; },
            contains(other) { return other === node || node.children.some(child => child.contains && child.contains(other)); },
            focus() { env.context.document.activeElement = node; },
            querySelector(selector) {
                for (const child of node.children) {
                    const match = selector.startsWith('.') ? (` ${child.className} `).includes(` ${selector.slice(1)} `) : child.tagName === selector;
                    if (match) return child;
                    const deep = child.querySelector && child.querySelector(selector);
                    if (deep) return deep;
                }
                return null;
            },
            get text() { return [node.textContent, ...node.children.map(child => child.text)].join(' ').trim(); }};
        return node;
    }
    const holder = el('div');
    holder.dataset = {guideKey: 'nowon', codes: 'nowon'};
    const sent = [];
    env.window.SoulibAnalytics = {track: (name, params) => sent.push([name, params])};
    env.context.document = {createElement: el, getElementById: id => (id === 'guide-save' ? holder : null),
        querySelector: () => null, querySelectorAll: () => [], activeElement: null};
    env.context.sessionStorage = {getItem: () => null, setItem() {}};
    prefs.save(['강남'], true);
    vm.runInContext(source('static/js/guide_page.js'), env.context);
    const button = holder.querySelector('button');
    assert.equal(button.text, '내 도서관으로 저장');
    assert.equal(button.attrs['aria-pressed'], 'false');
    button.listeners.click();
    assert.equal(holder.text, '내 도서관에 저장됨 검색 결과에 강남·노원 대출 상태가 먼저 나와요.');
    assert.equal(holder.querySelector('button').attrs['aria-pressed'], 'true');
    assert.deepEqual(plain(prefs.names()), ['강남', '노원']);
    holder.querySelector('.guide-save-button').listeners.click();
    assert.equal(holder.text, '내 도서관으로 저장', 'the same button takes it out, note gone');
    assert.deepEqual(plain(prefs.names()), ['강남']);
    assert.deepEqual(plain(sent), [['my_library_save', {source: 'guide_page', library: 'nowon', action: 'add', count: 2}],
        ['my_library_save', {source: 'guide_page', library: 'nowon', action: 'remove', count: 1}]]);
    // Already saved on arrival: '저장됨 · 빼기' without the note.
    prefs.add(['nowon']);
    env.context.SoulibGuidePage = env.window.SoulibGuidePage;
    env.window.SoulibGuidePage.drawSave(holder, false);
    assert.equal(holder.text, '내 도서관에 저장됨');
    // The note lists names 가나다순, like the search page's row, whatever order they were saved in.
    env.values.set(PREF_KEY, JSON.stringify({version: 1, libraries: [{code: 'mapo', name: '마포'}, {code: 'gangbuk', name: '강북'},
        {code: 'seoul', name: '서울도서관'}, {code: 'nowon', name: '노원'}]}));
    env.window.SoulibGuidePage.drawSave(holder, true);
    assert.equal(holder.text, '내 도서관에 저장됨 검색 결과에 강북·노원·마포·서울도서관 대출 상태가 먼저 나와요.');
    console.log('guide page save button: ok');

    // /libraries sort tabs: 많이 빌리는 순 (권수, 기간, 가나다), 오래 빌리는 순 (기간, 권수), 가나다순; no number last.
    const row = (name, count, days) => ({dataset: {name, count: String(count), days: String(days)}});
    const rows = [row('강남구', 5, 5), row('종로구', 10, 15), row('성동구', -1, -1), row('서울도서관', 20, 15), row('광진구', 7, 15), row('중구', 5, 14)];
    const order = by => env.window.SoulibGuidePage.sortRows(rows, by).map(item => item.dataset.name);
    assert.deepEqual(plain(order('count')), ['서울도서관', '종로구', '광진구', '중구', '강남구', '성동구']);
    assert.deepEqual(plain(order('days')), ['서울도서관', '종로구', '광진구', '중구', '강남구', '성동구']);
    assert.deepEqual(plain(order('name')), ['강남구', '광진구', '서울도서관', '성동구', '종로구', '중구']);
    console.log('guide list sort: ok');

    // Marks: lendable now → words stay '대출 가능'; out since the check → grey '대출 중'; no answer → kept.
    const mark = el('span');
    const classes = new Set();
    mark.classList = {add(name) { classes.add(name); }, remove(name) { classes.delete(name); }};
    const link = {dataset: {tag: 'morning_available'}};
    mark.closest = () => link;
    mark.textContent = '대출 가능';
    env.window.SoulibGuidePage.show(mark, null);
    assert.deepEqual([mark.textContent, link.dataset.tag, classes.size], ['대출 가능', 'morning_available', 0]);
    env.window.SoulibGuidePage.show(mark, {available: true});
    assert.deepEqual([mark.textContent, link.dataset.tag, classes.size], ['대출 가능', 'live_available', 0]);
    env.window.SoulibGuidePage.show(mark, {available: false});
    assert.deepEqual([mark.textContent, link.dataset.tag, [...classes]], ['대출 중', 'loaned', ['is-loaned']]);
    console.log('guide page marks: ok');
}
