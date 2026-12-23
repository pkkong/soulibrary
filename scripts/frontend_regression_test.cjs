/* Analytics contract regression without a browser, network, or dependencies. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../public/static/js/analytics.js'), 'utf8');

function page(url, referrer = '', options = {}) {
    const events = [];
    const scripts = [];
    const storage = new Map(options.optOut ? [['soulib.analytics.optOut', '1']] : []);
    const listeners = {};
    const window = {
        location: new URL(url),
        gtag: (...args) => events.push(args),
        addEventListener: (name, handler) => { listeners[name] = handler; },
    };
    const document = {
        referrer,
        head: {appendChild: script => scripts.push(script)},
        createElement: () => ({}),
        addEventListener: (name, handler) => { listeners[name] = handler; },
        querySelector: () => null,
        querySelectorAll: () => options.cards || [],
    };
    const localStorage = {
        getItem(key) { if (options.blockStorage) throw new Error('storage blocked'); return storage.get(key); },
        setItem(key, value) { if (options.blockStorage) throw new Error('storage blocked'); storage.set(key, value); },
        removeItem(key) { if (options.blockStorage) throw new Error('storage blocked'); storage.delete(key); },
    };
    vm.runInNewContext(source, {window, document, localStorage, URL, Set, Date});
    return {window, events, scripts, listeners, analytics: window.SoulibAnalytics};
}

const production = page('https://www.soulib.kr/search?q=URL_SECRET&contact=CONTACT_SECRET', 'https://example.com/article/private?token=REFERRER_SECRET');
assert.equal(production.analytics.isEnabled(), true);
assert.equal(production.scripts.length, 1);
assert.equal(production.events.filter(event => event[0] === 'event' && event[1] === 'page_view').length, 1);
assert(!JSON.stringify(production.events).includes('URL_SECRET'));
assert(!JSON.stringify(production.events).includes('REFERRER_SECRET'));
assert(production.analytics.track('search_result', {
    search_term: '허용된 검색어', field: 'author', provider_count: 1, library_count: 2,
    result_count: 3, duration_ms: 25, partial: true, failed_library_count: 1, real_failed_library_count: 1,
    contact: 'CONTACT_SECRET', page_url: 'https://example.com/PRIVATE_URL', slug: 'SHARED_SECRET',
}));
const sent = production.events.at(-1)[2];
assert.equal(sent.search_term, '허용된 검색어');
assert.equal(sent.failed_library_count, 1);
assert.equal(sent.real_failed_library_count, 1);
assert.equal(sent.partial, true);
assert.equal(sent.page_location, 'https://www.soulib.kr/search');
assert.equal(sent.page_referrer, 'https://example.com');
assert(!JSON.stringify(production.events).includes('CONTACT_SECRET'));
assert(!JSON.stringify(production.events).includes('SHARED_SECRET'));
assert(!JSON.stringify(production.events).includes('PRIVATE_URL'));
// 2-3: time to first books is a plain number; nothing else rides along.
production.analytics.track('search_result', {search_term: '허용된 검색어', first_result_ms: 2210.6, streamed: 'yes',
    first_result_title: 'TITLE_SECRET'});
assert.equal(production.events.at(-1)[2].first_result_ms, 2211);
assert.equal(production.events.at(-1)[2].first_result_bucket, '2-3s');
assert.equal(production.events.at(-1)[2].streamed, true);
assert(!JSON.stringify(production.events).includes('TITLE_SECRET'));
{
    const bucket = ms => { production.analytics.track('search_result', {search_term: 'x', first_result_ms: ms}); return production.events.at(-1)[2].first_result_bucket; };
    assert.deepEqual([0, 999, 1000, 1999.4, 2000, 3999, 4000, 5999, 6000, 25000].map(bucket),
        ['0-1s', '0-1s', '1-2s', '1-2s', '2-3s', '3-4s', '4-6s', '4-6s', '6s+', '6s+']);
    // No first-result time is "none", not "0-1s" (데이터팀 12-16).
    assert.deepEqual([undefined, null, '', 'soon', NaN].map(bucket), ['none', 'none', 'none', 'none', 'none']);
    production.analytics.track('search_result', {search_term: 'x'});
    assert.deepEqual([production.events.at(-1)[2].first_result_ms, production.events.at(-1)[2].first_result_bucket], [0, 'none']);
    production.analytics.track('search_start', {search_term: 'x', first_result_ms: 500});
    assert.equal(production.events.at(-1)[2].first_result_bucket, undefined, 'only on search_result');
}
production.analytics.track('search_result', {search_term: '허용된 검색어', first_result_ms: 'soon'});
assert.equal(production.events.at(-1)[2].first_result_ms, 0);
assert.equal(production.events.at(-1)[2].streamed, false);
assert.equal(production.analytics.track('unknown_event', {}), false);
production.analytics.track('search_error', {search_term: '허용된 검색어', error_type: 'secret response text', duration_ms: NaN});
assert.equal(production.events.at(-1)[2].error_type, 'unknown');
assert.equal(production.events.at(-1)[2].duration_ms, 0);

for (const url of [
    'http://localhost:5012/search?q=private',
    'http://127.0.0.1:5012/search',
    'https://preview.vercel.app/search',
    'https://www.soulib.kr/ops/health',
    'https://www.soulib.kr/admin',
    'https://www.soulib.kr/data_quality_admin',
]) {
    const disabled = page(url);
    assert.equal(disabled.analytics.isEnabled(), false, url);
    assert.equal(disabled.events.length, 0, url);
    assert.equal(disabled.scripts.length, 0, url);
    assert.equal(disabled.analytics.track('search_start', {search_term: 'private'}), false, url);
}
const sharedReferrer = page('https://www.soulib.kr/search', 'https://www.soulib.kr/shelf/SHARED_SECRET');
assert.equal(sharedReferrer.scripts.length, 1);
assert.equal(sharedReferrer.events.at(-1)[2].page_referrer, 'https://www.soulib.kr/shelf/shared');
assert(!JSON.stringify(sharedReferrer.events).includes('SHARED_SECRET'));
const shared = page('https://www.soulib.kr/shelf/SHARED_SECRET?token=PRIVATE_QUERY');
assert.equal(shared.analytics.isEnabled(), true);
assert.equal(shared.events.at(-1)[2].page_type, 'shared_shelf');
assert.equal(shared.events.at(-1)[2].page_location, 'https://www.soulib.kr/shelf/shared');
assert(!JSON.stringify(shared.events).includes('SHARED_SECRET'));
assert(!JSON.stringify(shared.events).includes('PRIVATE_QUERY'));
const opsReferrer = page('https://www.soulib.kr/search', 'https://www.soulib.kr/ops/health');
assert.equal(opsReferrer.events.length, 0);
assert.equal(opsReferrer.scripts.length, 0);
const optedOut = page('https://soulib.kr/search', '', {optOut: true});
assert.equal(optedOut.events.length, 0);
assert.equal(optedOut.analytics.isEnabled(), false);
const blockedStorage = page('https://soulib.kr/search', '', {blockStorage: true});
blockedStorage.analytics.setOptOut();
const before = blockedStorage.events.length;
assert.equal(blockedStorage.analytics.track('search_start', {search_term: 'private'}), false);
assert.equal(blockedStorage.events.length, before);
const detail = page('https://www.soulib.kr/live_book?key=PRIVATE_KEY&title=PRIVATE_TITLE');
detail.analytics.track('detail_open');
assert.equal(detail.events.at(-1)[2].page_location, 'https://www.soulib.kr/live_book');
assert(!JSON.stringify(detail.events).includes('PRIVATE_KEY'));
assert(!JSON.stringify(detail.events).includes('PRIVATE_TITLE'));
for (const publicPath of ['/blog/soulib-guide', '/books', '/books/%EC%95%84%EB%AA%AC%EB%93%9C', '/libraries', '/libraries/jongno', '/ebook-search', '/digital-library-search', '/seoul-ebook-library-search']) {
    const publicPage = page(`https://www.soulib.kr${publicPath}?token=PRIVATE_QUERY`);
    assert.equal(publicPage.events.at(-1)[2].page_location, `https://www.soulib.kr${publicPath}`);
    assert(!JSON.stringify(publicPage.events).includes('PRIVATE_QUERY'));
}
const blogCards = [{}, {}];
const blogPost = page('https://www.soulib.kr/blog/kimjang-cost-lowest-food-books?utm=PRIVATE_QUERY', '', {cards: blogCards});
function blogCardClick(href, title) {
    const card = {getAttribute: () => href, dataset: {searchTitle: title}};
    blogCards.push(card);
    blogPost.listeners.click({defaultPrevented: false, target: {closest: selector => selector === 'a.blog-search-card' ? card : null}});
    return blogPost.events.at(-1);
}
let clicked = blogCardClick('/books/%EC%95%84%EB%AA%AC%EB%93%9C', '아몬드');
assert.equal(clicked[1], 'blog_book_click');
assert.equal(clicked[2].destination, 'book_page');
assert.equal(clicked[2].book_title, '아몬드');
assert.equal(clicked[2].book_index, 3, 'card position in the post, counted from 1');
assert.equal(clicked[2].page_location, 'https://www.soulib.kr/blog/kimjang-cost-lowest-food-books');
clicked = blogCardClick('/search?q=PRIVATE_SEARCH', 'x'.repeat(300));
assert.equal(clicked[2].destination, 'search');
assert.equal(clicked[2].book_title.length, 100);
assert(!JSON.stringify(blogPost.events).includes('PRIVATE_SEARCH'));
assert.equal(clicked[2].book_index, 4);
blogPost.analytics.track('shelf_save', {list_count: 2, book_index: 3, title: 'PRIVATE_TITLE'});
assert.deepEqual([blogPost.events.at(-1)[2].list_count, blogPost.events.at(-1)[2].book_index], [2, 3], 'blog saves carry the card position');
assert(!JSON.stringify(blogPost.events.at(-1)).includes('PRIVATE_TITLE'));
blogPost.analytics.track('shelf_save', {list_count: 1});
assert.equal('book_index' in blogPost.events.at(-1)[2], false, 'saves elsewhere stay as before');
// Middle-button opens: their own "_aux" names, never doubling the click counts.
const middleCard = {getAttribute: () => '/books/%EC%95%84%EB%AA%AC%EB%93%9C', dataset: {searchTitle: '아몬드'}};
blogCards.push(middleCard);
let auxBefore = blogPost.events.length;
blogPost.listeners.auxclick({button: 1, defaultPrevented: false, target: {closest: selector => selector === 'a.blog-search-card' ? middleCard : null}});
assert.equal(blogPost.events.length, auxBefore + 1);
assert.deepEqual([blogPost.events.at(-1)[1], blogPost.events.at(-1)[2].destination, blogPost.events.at(-1)[2].book_index], ['blog_book_click_aux', 'book_page', 5]);
blogPost.listeners.auxclick({button: 2, defaultPrevented: false, target: {closest: selector => selector === 'a.blog-search-card' ? middleCard : null}});
assert.equal(blogPost.events.length, auxBefore + 1, 'right button opens a menu, not a page');
const outboundPage = page('https://www.soulib.kr/live_book?key=PRIVATE_KEY');
const libraryLink = {href: 'https://elib.example.go.kr/book?id=1', dataset: {analyticsProvider: 'YES24'}};
const onLibrary = selector => selector === 'a[data-analytics-provider]' ? libraryLink : null;
const outboundBefore = outboundPage.events.length;
outboundPage.listeners.click({defaultPrevented: false, target: {closest: onLibrary}});
outboundPage.listeners.auxclick({button: 1, defaultPrevented: false, target: {closest: onLibrary}});
outboundPage.listeners.auxclick({button: 2, defaultPrevented: false, target: {closest: onLibrary}});
assert.deepEqual(outboundPage.events.slice(outboundBefore).map(e => [e[1], e[2].provider]), [['library_outbound', 'YES24'], ['library_outbound_aux', 'YES24']]);
assert.equal('source' in outboundPage.events.at(-1)[2], false, 'library row clicks keep the old values');
const oddSource = {href: 'https://elib.example.go.kr/book?id=3', dataset: {analyticsProvider: 'YES24', analyticsSource: 'PRIVATE_X'}};
outboundPage.listeners.click({defaultPrevented: false, target: {closest: selector => selector === 'a[data-analytics-provider]' ? oddSource : null}});
assert.equal('source' in outboundPage.events.at(-1)[2], false, 'a tile click sends the provider only');
const sameSite = {href: 'https://www.soulib.kr/live_book#', dataset: {analyticsProvider: '교보'}};
outboundPage.listeners.auxclick({button: 1, defaultPrevented: false, target: {closest: selector => selector === 'a[data-analytics-provider]' ? sameSite : null}});
assert.equal(outboundPage.events.length, outboundBefore + 3, 'cards without a library address stay unrecorded');
assert(!JSON.stringify(blogPost.events).includes('PRIVATE_QUERY'));
production.analytics.track('my_library_available', {available_count: 4, loan_count: 3, read_count: 1, library_count: 2, kind: 'read', title: 'PRIVATE_TITLE', library: '강남'});
assert.deepEqual([production.events.at(-1)[1], production.events.at(-1)[2].available_count, production.events.at(-1)[2].loan_count,
    production.events.at(-1)[2].read_count, production.events.at(-1)[2].library_count, production.events.at(-1)[2].kind],
    ['my_library_available', 4, 3, 1, 2, undefined], 'the per-search summary keeps only counts');
assert(!JSON.stringify(production.events.at(-1)).includes('PRIVATE_TITLE') && !JSON.stringify(production.events.at(-1)).includes('강남'));
production.analytics.track('loan_filter', {state: 'on', shown: 9, hidden: 3, during_search: 1, search_term: 'PRIVATE_QUERY', library: '강남'});
{
    const sent = production.events.at(-1)[2];
    assert.deepEqual([sent.state, sent.shown, sent.hidden, sent.during_search], ['on', 9, 3, true]);
    assert(!JSON.stringify(sent).includes('PRIVATE_QUERY') && !JSON.stringify(sent).includes('강남') && !('search_term' in sent),
        'the loan switch event keeps only its counts: no search words or library names');
}
production.analytics.track('loan_filter', {state: 'whatever'});
assert.equal(production.events.at(-1)[2].state, 'off');
// Guide page events (GA4 dimensions source, library, action, tag, book_index registered 2026-12-17).
production.analytics.track('my_library_save', {source: 'guide_page', library: 'nowon', action: 'add', title: 'PRIVATE_TITLE'});
{
    const sent = production.events.at(-1)[2];
    assert.deepEqual([production.events.at(-1)[1], sent.source, sent.library, sent.action], ['my_library_save', 'guide_page', 'nowon', 'add']);
    assert(!JSON.stringify(sent).includes('PRIVATE_TITLE'));
}
production.analytics.track('my_library_save', {source: 'other', library: '노원 <x>', action: 'drop'});
assert.deepEqual([production.events.at(-1)[2].source, production.events.at(-1)[2].library, production.events.at(-1)[2].action], ['guide_page', '', 'add']);
// mylib-spec 3: the search row's sheet sets the whole list; count only, no names.
production.analytics.track('my_library_save', {source: 'search_row', action: 'add', count: 4, library: 'nowon', names: '강북,마포'});
{
    const sent = production.events.at(-1)[2];
    assert.deepEqual([sent.source, sent.action, sent.count, sent.library], ['search_row', 'set', 4, undefined]);
    assert(!JSON.stringify(sent).includes('강북'));
}
production.analytics.track('my_library_save', {source: 'guide_page', library: 'nowon', action: 'remove', count: 2});
assert.deepEqual([production.events.at(-1)[2].action, production.events.at(-1)[2].count], ['remove', 2]);
production.analytics.track('guide_book_click', {library: 'seodaemun', book_index: 3, tag: 'live_available', book_title: 'PRIVATE_TITLE'});
{
    const sent = production.events.at(-1)[2];
    assert.deepEqual([sent.library, sent.book_index, sent.tag], ['seodaemun', 3, 'live_available']);
    assert(!JSON.stringify(sent).includes('PRIVATE_TITLE'));
}
production.analytics.track('guide_book_click', {library: 'nowon', book_index: '7', tag: 'maybe'});
assert.deepEqual([production.events.at(-1)[2].book_index, production.events.at(-1)[2].tag], [7, 'none']);
production.analytics.track('my_library_available_click', {kind: 'anything'});
assert.deepEqual([production.events.at(-1)[1], production.events.at(-1)[2].kind], ['my_library_available_click', 'loan']);
production.analytics.setOptOut();
assert.equal(production.analytics.track('report_success'), false);
production.analytics.setOptOut(false);
assert.equal(production.analytics.track('report_success'), true);
assert.equal(production.events.at(-1)[2].success, true);
console.log('frontend_regression_test: ok (analytics isolation, redaction, allowed search terms, opt-out)');

// Run the real copy helpers against isolated DOM records; no browser or network.
function copyFunction(text, name) {
    const start = text.indexOf(`function ${name}(`);
    assert(start >= 0, `missing copy helper ${name}`);
    const body = text.slice(start).match(/\)\s*\{/);
    assert(body, `missing function body ${name}`);
    let end = start + body.index + body[0].indexOf('{'), depth = 1;
    while (depth && ++end < text.length) {
        if (text[end] === '{') depth++;
        else if (text[end] === '}') depth--;
    }
    assert.equal(depth, 0);
    return text.slice(start, end + 1);
}
const searchSource = fs.readFileSync(path.join(__dirname, '../public/static/js/search.js'), 'utf8');
const searchHelpers = ['setFeedbackText', 'showSearchFeedback', 'hasSearchFilters', 'failedSearchLibraryCount', 'unavailableLibraryNote',
    'realFailedLibraryCount', 'incompleteLibraryNote', 'showSearchOutcome']
    .map(name => copyFunction(searchSource, name)).join('\n');
function searchCopy(meta, resultCount, filters = []) {
    const records = Object.fromEntries(['status', 'search-feedback', 'search-feedback-text', 'search-retry',
        'search-reset-filters', 'search-zero-state', 'search-feedback-box', 'search-zero-title', 'search-zero-desc'].map(id => [id, {textContent: '', hidden: true}]));
    records.status.textContent = `검색 결과 ${resultCount}권`;
    const text = records['search-feedback-text'];
    text.children = [];
    text.replaceChildren = (...children) => { text.children = children; text.textContent = children.map(child => child.textContent).join(''); };
    const context = vm.createContext({document: {getElementById: id => records[id],
            createTextNode: value => ({textContent: value}), createElement: tag => ({tag, className: '', textContent: ''})},
        currentMeta: meta, currentResults: Array.from({length: resultCount}, () => ({})),
        selectedField: 'title_author', selectedProviders: new Set(filters), selectedLibraries: new Set(), refineQueryText: '',
        loanOnly: false, loanTotal: null});
    vm.runInContext(searchHelpers + '\nshowSearchOutcome();', context);
    return records;
}
for (const meta of [{}, {scope_limited: true}, {partial: false, failed_libraries: []},
    {counts_partial_reasons: ['query_scope']}, {partial: true, failed_libraries: [], scope_limited: true}]) {
    const records = searchCopy(meta, 1);
    assert.equal(records['search-feedback'].hidden, true, 'scope/pending flags must not imply upstream failure');
    assert.equal(records['search-retry'].hidden, true);
}
let records = searchCopy({partial: false}, 0);
// Zero results: the empty-screen look (icon, '검색 결과가 없어요', hint), no notice box without filters.
assert.equal(records['search-zero-state'].hidden, false);
assert.equal(records['search-feedback'].hidden, false);
assert.equal(records['search-feedback-box'].hidden, true);
assert.equal(records['search-zero-title'].textContent, '검색 결과가 없어요');
assert.equal(records['search-zero-desc'].textContent, '제목을 줄이거나 저자로 검색해보세요.');
assert.equal(records.status.textContent, '검색 결과 0권');
assert.equal(records['search-reset-filters'].hidden, true);
records = searchCopy({scope_limited: true}, 0, ['교보']);
assert.equal(records['search-reset-filters'].hidden, false);
assert.equal(records['search-feedback-text'].textContent, '필터를 적용한 결과예요.');
assert.equal(records['search-feedback-box'].hidden, false);
// Few libraries answered (filter picked 3, 2 failed): case 3/6, counts only.
const failures = {partial: true, failed_libraries: ['mapo', 'seongbuk'], searched_libraries: 3, successful_libraries: 1,
    failed_library_names: ['마포', '성북']};
records = searchCopy(failures, 1);
assert.equal(records['search-feedback-text'].textContent, '도서관 2곳은 확인하지 못했어요.');
assert.equal(records.status.textContent, '검색 결과 1권');
assert.equal(records['search-retry'].hidden, false);
records = searchCopy(failures, 0);
assert.equal(records.status.textContent, '', 'an unsure zero must not claim a completed zero');
assert.equal(records['search-feedback-text'].textContent, '도서관 1곳에는 없고, 2곳은 확인하지 못했어요.');
assert.equal(records['search-zero-state'].hidden, false, 'an unsure zero gets the zero screen titled 아직 다 찾지 못했어요');
assert.equal(records['search-zero-title'].textContent, '아직 다 찾지 못했어요');
assert.equal(records['search-zero-desc'].textContent, '잠시 후 다시 검색해보세요.');
assert.equal(records['search-retry'].hidden, false);
// A library that sent only part of its list (later pages ran out of time): said in the same note.
const partOnly = {partial: true, failed_libraries: [], searched_libraries: 35, successful_libraries: 35,
    incomplete_libraries: ['jongno'], incomplete_library_names: ['종로']};
records = searchCopy(partOnly, 8);
assert.equal(records['search-feedback-text'].textContent, '종로는 일부 결과만 가져왔어요.');
assert.equal(records['search-feedback-box'].hidden, false);
assert.equal(records['search-retry'].hidden, false, 'a retry can bring the rest of the list');
assert.equal(records.status.textContent, '검색 결과 8권');
records = searchCopy({...failures, incomplete_libraries: ['jongno'], incomplete_library_names: ['종로']}, 1);
assert.equal(records['search-feedback-text'].textContent, '도서관 2곳은 확인하지 못했어요. 종로는 일부 결과만 가져왔어요.',
    'failures first, then the partial library, in one note');
records = searchCopy({...partOnly, incomplete_libraries: ['jongno', 'gangseo'], incomplete_library_names: ['종로', '강서']}, 3);
assert.equal(records['search-feedback-text'].textContent, '도서관 2곳(종로·강서)은 일부 결과만 가져왔어요.');
records = searchCopy({...partOnly, incomplete_library_names: ['종로', '강서', '강남']}, 3);
assert.equal(records['search-feedback-text'].textContent, '도서관 3곳(종로·강서·강남)은 일부 결과만 가져왔어요.');
records = searchCopy({...partOnly, incomplete_library_names: ['종로', '강서', '강남', '마포']}, 3);
assert.equal(records['search-feedback-text'].textContent, '도서관 4곳은 일부 결과만 가져왔어요.', 'four or more are counted');
records = searchCopy({...failures, incomplete_library_names: ['종로', '강서', '강남', '마포', '성동']}, 1);
assert.equal(records['search-feedback-text'].textContent, '도서관 2곳은 확인하지 못했어요. 도서관 5곳은 일부 결과만 가져왔어요.');
records = searchCopy({...partOnly, incomplete_library_names: ['서울도서관']}, 3);
assert.equal(records['search-feedback-text'].textContent, '서울도서관은 일부 결과만 가져왔어요.', 'particle follows the final sound');
records = searchCopy({...partOnly, partial: false, incomplete_libraries: [], incomplete_library_names: []}, 8);
assert.equal(records['search-feedback'].hidden, true, 'a complete answer shows no note');
// Case 4: nobody answered.
records = searchCopy({partial: true, searched_libraries: 3, successful_libraries: 0, failed_libraries: []}, 0);
assert.equal(records.status.textContent, '');
assert.equal(records['search-feedback-text'].textContent, '검색 결과를 불러오지 못했어요.');
assert.equal(records['search-retry'].hidden, false);
for (const diagnostics of [[{error_count: 2}], [{errors: [{library_code: 'mapo'}, {library_code: 'seongbuk'}]}]]) {
    records = searchCopy({partial: true, failed_libraries: [], diagnostics, searched_libraries: 34, successful_libraries: 32}, 1);
    assert.equal(records['search-feedback-text'].textContent, '도서관 2곳은 확인하지 못했어요.', 'legacy diagnostic errors must survive an empty additive array');
    assert.equal(records['search-retry'].hidden, false);
}
// Libraries skipped as known-unreachable: named, calm, and without a retry button (cases 1 and 7).
const knownGap = {partial: true, failed_libraries: ['songpa_owned', 'seongdong'], searched_libraries: 34,
    successful_libraries: 32, unavailable_libraries: ['songpa_owned', 'seongdong'], unavailable_library_names: ['송파', '성동'],
    failed_library_names: []};
records = searchCopy(knownGap, 2);
assert.equal(records['search-feedback-text'].textContent, '현재 연결되지 않는 도서관(송파·성동)은 확인하지 못했어요.');
assert.deepEqual(records['search-feedback-text'].children.map(child => child.tag === 'wbr' ? '|' : child.textContent),
    ['현재 연결되지 않는 도서관', '(송파·', '|', '성동)은', ' 확인하지 못했어요.']);
// Twelve unreachable libraries: every name but the last may wrap, so nothing is pushed off a narrow screen.
const twelve = Array.from({length: 12}, (_, i) => `도서관${i + 1}`);
const twelveRecords = searchCopy({...knownGap, failed_libraries: twelve.map((_, i) => `c${i}`), unavailable_libraries: twelve.map((_, i) => `c${i}`),
    unavailable_library_names: twelve, successful_libraries: 22}, 0);
const twelveParts = twelveRecords['search-feedback-text'].children;
assert.equal(twelveParts.filter(child => child.tag === 'wbr').length, 11);
assert.deepEqual(twelveParts.filter(child => child.className === 'search-feedback-keep').map(child => child.textContent), ['도서관12)은']);
assert.equal(twelveRecords['search-feedback-text'].textContent, `현재 연결되지 않는 도서관(${twelve.join('·')})은 확인하지 못했어요.`);
// One name in brackets stays whole: "(송파)은".
const oneRecords = searchCopy({...knownGap, failed_libraries: ['songpa_owned'], unavailable_libraries: ['songpa_owned'], unavailable_library_names: ['송파']}, 0);
assert.deepEqual(oneRecords['search-feedback-text'].children.filter(child => child.className === 'search-feedback-keep').map(child => child.textContent), ['(송파)은']);
assert.equal(records['search-retry'].hidden, true);
assert.equal(records.status.textContent, '검색 결과 2권');
records = searchCopy(knownGap, 0);
assert.equal(records['search-feedback-text'].textContent, '현재 연결되지 않는 도서관(송파·성동)은 확인하지 못했어요.');
assert.equal(records['search-zero-state'].hidden, false);
assert.equal(records['search-retry'].hidden, true);
assert.equal(records.status.textContent, '검색 결과 0권');
// Case 2: zero books, a few real failures: say there are none, name what was not checked, offer retry.
const someFail = {...knownGap, failed_libraries: ['yeongdeungpo', 'seongbuk', 'songpa_owned', 'seongdong'], successful_libraries: 30,
    failed_library_names: ['영등포', '성북']};
records = searchCopy(someFail, 0);
assert.equal(records['search-feedback-text'].textContent, '도서관 4곳(영등포·성북·송파·성동)은 확인하지 못했어요.');
assert.equal(records['search-zero-state'].hidden, false, 'named gaps: the zero screen, then the note with 다시 검색');
// Only the last name, ")" and the particle are kept together; the list can wrap after each "·".
assert.deepEqual(records['search-feedback-text'].children.map(child => child.tag === 'wbr' ? '|' : child.textContent),
    ['도서관 4곳', '(영등포·', '|', '성북·', '|', '송파·', '|', '성동)은', ' 확인하지 못했어요.']);
assert.deepEqual(records['search-feedback-text'].children.filter(child => child.className === 'search-feedback-keep').map(child => child.textContent),
    ['성동)은'], 'the particle never starts a line alone');
assert.equal(records.status.textContent, '검색 결과 0권', 'the result line stays');
assert.equal(records['search-retry'].hidden, false);
assert.equal(records['search-reset-filters'].hidden, true);
records = searchCopy(someFail, 0, ['교보']);
assert.equal(records['search-reset-filters'].hidden, false, 'filters can still be cleared');
// Case 5: books found, a few real failures: named under the list.
records = searchCopy(someFail, 6);
assert.equal(records['search-feedback-text'].textContent, '도서관 4곳(영등포·성북·송파·성동)은 확인하지 못했어요.');
assert.equal(records.status.textContent, '검색 결과 6권');
assert.equal(records['search-retry'].hidden, false);
// A real failure alongside known gaps, three in all.
records = searchCopy({...knownGap, failed_libraries: ['songpa_owned', 'seongdong', 'mapo'], successful_libraries: 31,
    failed_library_names: ['마포']}, 2);
assert.equal(records['search-feedback-text'].textContent, '도서관 3곳(마포·송파·성동)은 확인하지 못했어요.');
assert.equal(records['search-retry'].hidden, false);
// Case 3/6: many failures: counts only.
const manyFail = {partial: true, searched_libraries: 34, successful_libraries: 22, unavailable_libraries: ['songpa_owned', 'seongdong'],
    unavailable_library_names: ['송파', '성동'], failed_libraries: Array.from({length: 12}, (_, i) => i < 2 ? ['songpa_owned', 'seongdong'][i] : `lib${i}`),
    failed_library_names: Array.from({length: 10}, (_, i) => `구${i}`)};
records = searchCopy(manyFail, 0);
assert.equal(records['search-feedback-text'].textContent, '도서관 22곳에는 없고, 12곳은 확인하지 못했어요.');
assert.equal(records.status.textContent, '');
assert.equal(records['search-retry'].hidden, false);
records = searchCopy(manyFail, 6);
assert.equal(records['search-feedback-text'].textContent, '도서관 12곳은 확인하지 못했어요.');
assert.equal(records.status.textContent, '검색 결과 6권');
// Names missing (older cached answer): counts only, never a wrong name.
records = searchCopy({...someFail, failed_library_names: undefined}, 0);
assert.equal(records['search-feedback-text'].textContent, '도서관 30곳에는 없고, 4곳은 확인하지 못했어요.');
// Every library unavailable is still a failure, not a calm note.
records = searchCopy({...knownGap, successful_libraries: 0}, 0);
assert.equal(records['search-retry'].hidden, false);
assert.equal(records['search-feedback-text'].textContent, '검색 결과를 불러오지 못했어요.');
const detailSource = fs.readFileSync(path.join(__dirname, '../web/templates/live_book.html'), 'utf8');
const detailHelper = ['cardName', 'namesWithoutTile', 'updateDetailFailureNote'].map(name => copyFunction(detailSource, name)).join('\n');
for (const [reasons, hidden] of [[[], true], [['scope_limited'], true], [['query_scope'], true],
    [['upstream_failure'], false], [['deadline'], false], [['scope_limited', 'upstream_failure', 'deadline'], false]]) {
    const note = {hidden: false, textContent: ''};
    const context = vm.createContext({document: {querySelector: () => note, querySelectorAll: () => []}, reasons});
    vm.runInContext(detailHelper + '\nupdateDetailFailureNote(reasons);', context);
    assert.equal(note.hidden, hidden);
    assert.equal(note.textContent, hidden ? '' : '일부 도서관의 소장 정보를 불러오지 못했어요.');
}
for (const [reasons, names, text, tiles = []] of [
    // 12-20: '송파 not checked' stood under a 송파 tile that lends (its other e-library).
    [['library_unavailable'], ['송파'], '', ['강남', '송파']],
    [['library_unavailable'], ['송파', '성동'], '현재 연결되지 않는 도서관(성동)의 소장 여부는 확인하지 못했어요.', ['송파']],
    [['library_unavailable'], ['송파', '성동'], '현재 연결되지 않는 도서관(송파·성동)의 소장 여부는 확인하지 못했어요.'],
    [['library_unavailable'], undefined, '현재 연결되지 않는 일부 도서관의 소장 여부는 확인하지 못했어요.'],
    [['library_unavailable', 'deadline'], ['송파'], '일부 도서관의 소장 정보를 불러오지 못했어요.'],
]) {
    const note = {hidden: true, textContent: ''};
    const context = vm.createContext({document: {querySelector: () => note,
        querySelectorAll: () => tiles.map(name => ({querySelector: () => ({textContent: name})}))}, reasons, names});
    vm.runInContext(detailHelper + '\nupdateDetailFailureNote(reasons, names);', context);
    assert.equal(note.hidden, !text);
    assert.equal(note.textContent, text);
}
// The summary counts libraries, not tiles (12-18); the button and the line under it are gone (12-20).
{
    const el = () => ({hidden: false, textContent: '', dataset: {}, children: [], removeAttribute() {}, replaceChildren(...c) { this.children = c; this.textContent = c.map(x => x.textContent).join(''); }});
    const parts = {line: el()};
    const box = {hidden: true, querySelector: s => { assert.equal(s, '[data-summary-line]'); return parts.line; }};
    const card = (name, state, href = 'https://lib.example/' + name) => ({href, dataset: {analyticsProvider: '교보'},
        getAttribute: () => href, querySelector: s => (s === '.lib-status.is-loading' ? (state === 'pending' ? {} : null) : {textContent: name}),
        classList: {contains: c => c === 'status-' + state}});
    const sctx = vm.createContext({document: {querySelector: () => box, createElement: () => ({textContent: ''}), createTextNode: text => ({textContent: text})},
        Map, Array, String, Set});
    vm.runInContext(['cardName', 'cardState', 'stateRank', 'cardPlace', 'bestCard', 'groupPlaces', 'updateSummary'].map(name => copyFunction(detailSource, name)).join('\n'), sctx);
    sctx.updateSummary([card('양천', 'reserved'), card('양천', 'available'), card('동작', 'available'), card('광진', 'reserved')]);
    assert.equal(parts.line.textContent, '2곳에서 지금 빌릴 수 있어요', 'one library with two tiles counts once');
    sctx.updateSummary([card('광진', 'reserved'), card('구로', 'reserved')]);
    assert.equal(parts.line.textContent, '지금은 모두 대출 중이에요');
    sctx.updateSummary([card('광진', 'pending'), card('구로', 'reserved')]);
    assert.equal(parts.line.textContent, '빌릴 수 있는 곳을 찾고 있어요');
    sctx.updateSummary([card('광진', 'unknown'), card('구로', 'reserved')]);
    assert.equal(parts.line.textContent, '대출 상태는 도서관에서 확인해 주세요');
    // 12-18 CEO: one library is one place. 서초 소장 on loan + 서초 구독형 = 서초 lends now, counted once.
    const coded = (name, code, state, extra = {}) => Object.assign(card(name, state), {dataset: Object.assign({analyticsProvider: '교보', libraryCode: code, reserved: '0'}, extra)});
    const seocho = coded('서초', 'seocho', 'reserved', {reserved: '4'});
    const seochoSubs = coded('서초', 'seocho_subs', 'available', {serviceType: 'Subscription'});
    const gangdong = coded('강동', 'gangdong_owned', 'reserved', {reserved: '1'});
    sctx.updateSummary([seocho, seochoSubs, gangdong]);
    assert.equal(parts.line.textContent, '1곳에서 지금 빌릴 수 있어요');
    assert.equal(sctx.bestCard([seocho, seochoSubs]), seochoSubs, 'the row stands for the way that lends now');
    const waitA = coded('도봉', 'dobong', 'reserved', {reserved: '3'});
    const waitB = coded('도봉', 'dobong', 'reserved', {reserved: '1', analyticsProvider: 'YES24'});
    assert.equal(sctx.bestCard([waitA, waitB]), waitB, 'on loan everywhere: the shorter wait');
    assert.equal(sctx.groupPlaces([seocho, seochoSubs, gangdong, waitA, waitB]).size, 3);
    vm.runInContext(copyFunction(detailSource, 'placeKinds'), sctx);
    assert.equal(sctx.placeKinds([seochoSubs]), '구독형');
    assert.equal(sctx.placeKinds([seocho, seochoSubs]), '소장·구독형');
    assert.equal(sctx.placeKinds([waitA, waitB]), '교보·YES24');
    assert.equal(sctx.placeKinds([seocho]), '', 'one plain way needs no note');
}
// 12-20 QA: 광진's 구독형 (기타) joins late while its 소장 (교보) is on loan. One tile must be left, the one
// that lends, when (a) the reader scrolled before the order settled, (b) the full list came after it settled.
{
    class Tile {
        constructor(name, code, provider, state, type = 'Owned') {
            this.name = {textContent: name, scrollWidth: 1, clientWidth: 1};
            this.dataset = {libraryCode: code, analyticsProvider: provider, serviceType: type, reserved: '0', statusOrder: state === 'available' ? '0' : '2'};
            this.classes = new Set(['status-' + state]);
            this.classList = {contains: c => this.classes.has(c), toggle: (c, on) => { on ? this.classes.add(c) : this.classes.delete(c); }};
        }
        querySelector(s) { return s === '.lib-badge-name' ? this.name : s === '.lib-status.is-loading' ? (this.classes.has('status-pending') ? {} : null) : null; }
        closest(s) { return s === '.lib-card' ? this : null; }
        focus() { this.page.document.activeElement = this; }
        get label() { return `${this.parentElement.label} ${this.name.textContent}`; }
    }
    const openPage = () => {
        const page = {clock: 1000, timers: [], groups: [], listeners: {}};
        const all = () => page.groups.flatMap(group => group.tiles);
        const root = {classList: {add() {}, remove() {}, toggle() {}},
            querySelectorAll: s => (s.includes('.lib-badge-name') ? [] : s === '.lib-card[data-slot]' ? all().filter(t => t.dataset.slot) : all())};
        page.document = {activeElement: null, createComment: () => ({}),
            querySelector: s => (s === '[data-live-library-groups]' ? root : null),
            querySelectorAll: s => (s === '[data-lib-group]' ? page.groups : s.includes('[data-slot]') ? all().filter(t => t.dataset.slot) : all())};
        const context = vm.createContext({document: page.document, performance: {now: () => page.clock}, Map, Array, String, Number, Math, setRowKinds() {},
            rowSub: () => '', updateSummary() {}, window: {setTimeout: f => page.timers.push(f), clearTimeout() {}}});
        const constant = name => detailSource.match(new RegExp(`const ${name} = .*;`))[0].replace('const', 'var');
        vm.runInContext([constant('SLOTS'), constant('ORDER')].concat(['cardName', 'cardState', 'stateRank', 'cardPlace', 'bestCard', 'groupPlaces',
            'compareStatus', 'sortGroup', 'nextSlot', 'holdSlots', 'sortGroups', 'fitNames', 'updateLibraryList', 'joinTwins', 'settleOrder', 'guardPress', 'endPress']
            .map(name => copyFunction(detailSource, name))).join('\n'), context);
        page.context = context;
        page.list = groups => {  // what the page does each time a list is drawn
            page.groups = groups.map(([label, tiles]) => {
                const group = {label, tiles, closest: () => null,
                    querySelectorAll: s => group.tiles.filter(t => !s.includes(':not(.is-merged)') || !t.classes.has('is-merged')),
                    appendChild(t) { group.tiles = group.tiles.filter(x => x !== t).concat(t); t.parentElement = group; }};
                tiles.forEach(t => { t.parentElement = group; t.page = page; });
                return group;
            });
            context.sortGroups();
            context.updateLibraryList();
        };
        page.shown = () => all().filter(t => !t.classes.has('is-merged')).map(t => t.label);
        page.tile = label => all().find(t => t.label === label);
        page.press = (type, tile) => { const event = {type, target: tile, stopped: false, preventDefault() { this.stopped = true; }, stopPropagation() {}}; context.guardPress(event); return event.stopped; };
        return page;
    };
    const first = () => [['교보', [new Tile('강서', 'gangseo', '교보', 'reserved'), new Tile('광진', 'gwangjin', '교보', 'reserved'), new Tile('노원', 'nowon', '교보', 'reserved')]],
        ['기타', [new Tile('금천', 'geumcheon', '기타', 'reserved')]]];
    const full = () => { const list = first(); list[1][1].unshift(new Tile('광진', 'gwangjin_subs', '기타', 'available', 'Subscription')); return list; };
    const one = ['교보 강서', '교보 노원', '기타 금천', '기타 광진'];

    const scrolled = openPage();
    scrolled.list(first());
    scrolled.context.ORDER.started = true;
    scrolled.list(full());
    scrolled.context.settleOrder();
    assert.deepEqual(scrolled.shown(), one, '(a) scrolled first: one 광진, the one that lends, and nothing else re-ordered');

    const late = openPage();
    late.list(first());
    late.context.settleOrder();
    late.list(full());
    assert.deepEqual(late.shown(), one, '(b) full list after the order settled: one 광진');
    assert.equal(late.press('click', late.tile('교보 노원')), true, 'a press right after the tiles close up is ignored');
    late.clock += 401;
    assert.equal(late.press('click', late.tile('교보 노원')), false, 'and works again 0.4s later');

    const pressed = openPage();
    pressed.list(first());
    pressed.context.settleOrder();
    pressed.press('pointerdown', pressed.tile('교보 노원'));
    pressed.list(full());
    assert.equal(pressed.shown().length, 5, 'no tile moves under a finger');
    pressed.tile('교보 광진').focus();
    pressed.context.endPress();
    assert.equal(pressed.press('click', pressed.tile('교보 노원')), false, 'the press in progress goes through');
    pressed.timers.pop()();
    assert.deepEqual(pressed.shown(), one, 'joined once the press is over');
    assert.equal(pressed.document.activeElement.label, '기타 광진', 'focus moves to the tile that stays');

    // Sorted after 4 seconds, and once more when the slow libraries have answered.
    const slow = openPage();
    const [[, tiles]] = first();
    slow.list([['교보', tiles]]);
    slow.context.settleOrder();
    const lends = new Tile('노원', 'nowon', '교보', 'available');
    slow.list([['교보', [tiles[0], tiles[1], lends]]]);
    assert.deepEqual(slow.shown(), ['교보 강서', '교보 광진', '교보 노원'], 'an answer alone moves nothing');
    slow.context.settleOrder();
    assert.deepEqual(slow.shown(), ['교보 노원', '교보 강서', '교보 광진'], 'the late library that lends comes first at the end');
    slow.list([['교보', [new Tile('강서', 'gangseo', '교보', 'available'), tiles[1], lends]]]);
    slow.context.ORDER.started = true;
    const before = slow.shown();
    slow.context.settleOrder();
    assert.deepEqual(slow.shown(), before, 'not once the reader has started on the list');

    const asking = openPage();
    asking.list(first());
    asking.context.settleOrder();
    const waiting = full();
    waiting[0][1][1] = new Tile('광진', 'gwangjin', '교보', 'pending');
    asking.list(waiting);
    assert.deepEqual(asking.shown(), ['교보 강서', '교보 광진', '교보 노원', '기타 금천'], 'nothing opens while the tile in view is still asking');
}
console.log('frontend status-copy regression: ok (complete zero, real failures, diagnostic compatibility, scope/pending, detail provenance, known unavailable libraries)');


// 2026-12-08: holdings count, status copy, shelf availability helper.
{
    const searchSource = fs.readFileSync(path.join(__dirname, '../public/static/js/search.js'), 'utf8');
    const ctx = vm.createContext({loanOnly: false, holdingsPending: false, loanStatus: null});
    vm.runInContext(['placeKey', 'holdingLibraryCount', 'holdingsLabel', 'libraryLoanState', 'bookLoanState', 'loanLibraryCount'].map(name => copyFunction(searchSource, name)).join('\n'), ctx);
    assert.equal(ctx.holdingLibraryCount({libraries: [{code: 'gwanak'}, {code: 'mapo'}, {code: 'gwanak'}]}), 2);
    // 12-18 CEO: one library is one place, as on the book page: 강동 소장 + 구독 = 1, repeated codes once.
    assert.equal(ctx.holdingLibraryCount({libraries: [{code: 'gangnam'}, {code: 'gangdong_owned'},
        {code: 'gangdong_subs'}, {code: 'gangnam'}]}), 2);
    assert.equal(ctx.holdingLibraryCount({libraries: [{code: 'seodaemun_owned'}, {code: 'seodaemun_sam'}]}), 2, 'a separate library stays apart');
    assert.equal(ctx.holdingLibraryCount({libraries: [], counts: {total: 3}}), 3);
    assert.equal(ctx.holdingLibraryCount({}), 0);
    assert.equal(ctx.holdingsLabel({}), '');
    assert.equal(ctx.holdingsLabel({libraries: [{code: 'a'}]}), '도서관 1곳');

    const detailSource = fs.readFileSync(path.join(__dirname, '../web/templates/live_book.html'), 'utf8');
    const fmt = vm.createContext({});
    vm.runInContext(copyFunction(detailSource, 'formatAvailability'), fmt);
    assert.equal(fmt.formatAvailability({total: 2, loaned: 1, reserved: 0}), '대출 가능', 'no fractions on screen');
    assert.equal(fmt.formatAvailability({total: 2, loaned: 2, reserved: 0}), '대출 중');
    assert.equal(fmt.formatAvailability({total: 2, loaned: 2, reserved: 19}), '대출 중 · 대기 19명');
    assert.equal(fmt.formatAvailability({total: 2, loaned: 1, reserved: 3}), '예약 중 · 대기 3명');
    // Status parts wrap as whole blocks: "대출 중 ·" / "대기 1명", same text for readers.
    const node = text => ({text, className: '', set textContent(value) { this.text = value; }, get textContent() { return this.text; }});
    const wrap = vm.createContext({document: {createElement: () => node(''), createTextNode: text => node(text)}});
    vm.runInContext(copyFunction(detailSource, 'setStatusText'), wrap);
    const holder = {children: [], set textContent(value) { this.children = [node(value)]; },
        get textContent() { return this.children.map(child => child.textContent).join(''); },
        replaceChildren(...children) { this.children = children; }};
    wrap.setStatusText(holder, '대출 중 · 대기 1명');
    assert.equal(holder.textContent, '대출 중 · 대기 1명');
    assert.deepEqual(holder.children.filter(child => child.className === 'lib-status-part').map(child => child.textContent), ['대출 중', '대기 1명']);
    assert.deepEqual(holder.children.filter(child => child.className === 'lib-status-sep').map(child => child.textContent), [' · ']);
    wrap.setStatusText(holder, '대출 가능');
    assert.equal(holder.children.length, 1);
    assert.equal(holder.textContent, '대출 가능');

    // The shelf helper must build the same status URL as the detail page.
    const statusContext = vm.createContext({window: {}, URLSearchParams});
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../public/static/js/library_status.js'), 'utf8'), statusContext);
    const helper = statusContext.window.SoulibLibraryStatus;
    const detailUrl = vm.createContext({URLSearchParams, BOOK_TITLE: '검증 도서'});
    vm.runInContext(copyFunction(detailSource, 'statusUrl'), detailUrl);
    const samples = [
        ['kyobo', {code: 'mapo', platform_code: 'Kyobo_New', brcd: 'B1', ctts_dvsn_code: '001', ctgr_id: 'C', sntn_auth_code: 'S'}],
        ['dobong', {code: 'dobong', platform_code: 'Kyobo', brcd: 'B2', product_cd: 'P', category_id: 'K'}],
        ['yes24', {code: 'gwanak', platform_code: 'YES24', goods_id: '123'}],
        ['bookcube', {code: 'geumcheon', platform_code: 'Bookcube', content_id: 'A1'}],
        ['gangnam', {code: 'gangnam', platform_code: 'Gangnam', content_id: 'G1'}],
        ['eunpyeong', {code: 'eunpyeong', platform_code: 'Eunpyeong', content_id: 'E1'}],
        ['seoul', {code: 'seoul', platform_code: 'SeoulLibrary', content_id: 'S1'}],
        ['sen', {code: 'sen_owned', platform_code: 'SeoulEducation', content_id: 'N1'}],
    ];
    for (const [kind, lib] of samples) {
        const card = {dataset: {serviceType: '', statusKind: kind, libraryCode: lib.code, brcd: lib.brcd || '',
            goodsId: lib.goods_id || '', contentId: lib.content_id || '', ctts: lib.ctts_dvsn_code || '',
            ctgr: lib.ctgr_id || '', sntn: lib.sntn_auth_code || '', productCd: lib.product_cd || '', categoryId: lib.category_id || ''}};
        assert.equal(helper.kind(lib), kind);
        assert.equal(helper.url(lib, '검증 도서'), detailUrl.statusUrl(card), kind);
    }
    assert.equal(helper.supported({code: 'mapo', platform_code: 'Kyobo_New'}), false, 'missing brcd');
    assert.equal(helper.supported({code: 'songpa_subs', platform_code: 'Kyobo_New', brcd: 'B', service_type: 'Subscription'}), false);
    assert.deepEqual(JSON.parse(JSON.stringify(helper.availability({total: 1, loaned: 0, reserved: 0}))), {available: true, free: 1, total: 1, reserved: 0});
    assert.equal(helper.availability({total: 0}), null);
    // 서울도서관 '전자책(구독형)' reads now; more out than held is unknown, never "out" (QA 2026-12-16).
    assert.equal(helper.availability({total: 1, loaned: 23, reserved: 0, subscription: true}).available, true);
    assert.equal(helper.availability({total: 1, loaned: 1, reserved: 0, subscription: true}).available, true);
    assert.equal(helper.availability({total: 1, loaned: 13, reserved: 0}), null);
    assert.equal(helper.availability({total: 1, loaned: 1, reserved: 0}).available, false);
    const compacted = helper.compact([
        {code: 'mapo', platform_code: 'Kyobo_New', brcd: 'B1', name: '마포', homepage_url: 'drop', provider: 'drop'},
        {code: 'mapo', platform_code: 'Kyobo_New', brcd: 'B1'},
        {platform_code: 'YES24'},
        ...Array.from({length: 50}, (_, i) => ({code: `x${i}`, goods_id: String(i), platform_code: 'YES24'})),
    ]);
    assert.equal(compacted.length, 40);
    assert.deepEqual(JSON.parse(JSON.stringify(compacted[0])), {code: 'mapo', platform_code: 'Kyobo_New', brcd: 'B1'});
    assert.equal(helper.compact(null).length, 0);
}
{
    const shelfUi = fs.readFileSync(path.join(__dirname, '../public/static/js/my_shelf.js'), 'utf8');
    const statusSrc = fs.readFileSync(path.join(__dirname, '../public/static/js/library_status.js'), 'utf8');
    const myAvailSrc = fs.readFileSync(path.join(__dirname, '../public/static/js/my_availability.js'), 'utf8');
    const responses = new Map();
    let savedLibraries = [];
    const ctx = vm.createContext({window: {SoulibLibraryPreferences: {read: () => savedLibraries}}, URLSearchParams, Map, Set, Promise, Error, availabilityByKey: new Map(),
        cleanText: value => String(value || '').trim(),
        requestLibraryStatus: async url => { if (!responses.has(url)) throw new Error('down'); return responses.get(url); }});
    const asyncNames = new Set(['askLibrary', 'checkOwnLibraries', 'checkBookAvailability']);
    vm.runInContext(statusSrc + '\n' + myAvailSrc + '\nconst libraryStatus = window.SoulibLibraryStatus;\n' +
        ['libraryLabel', 'askLibrary', 'savedLibraryHoldings', 'checkOwnLibraries', 'checkBookAvailability', 'availabilitySummary']
            .map(name => (asyncNames.has(name) ? 'async ' : '') + copyFunction(shelfUi, name)).join('\n'), ctx);
    const yes = code => ({code, platform_code: 'YES24', goods_id: code, short: code});
    const urlFor = code => ctx.window.SoulibLibraryStatus.url(yes(code), 't');
    const run = (libraries, budget = {left: 150}) => vm.runInContext('checkBookAvailability', ctx)({title: 't', libraries}, budget);
    (async () => {
        responses.set(urlFor('a'), {status: {total: 1, loaned: 1, reserved: 4}});
        responses.set(urlFor('b'), {status: {total: 2, loaned: 2, reserved: 2}});
        assert.equal((await run([yes('a'), yes('b')])).text, '모두 대출 중 · 최소 대기 2명');
        assert.equal((await run([yes('a'), yes('down')])).text, '확인한 곳은 대출 중 · 최소 대기 4명');
        assert.equal((await run([yes('down')])).text, '확인 실패 · 상세에서 확인');
        assert.equal((await run([])).reason, 'legacy');
        responses.set(urlFor('c'), {status: {total: 1, loaned: 0, reserved: 0}});
        assert.equal((await run([yes('a'), yes('c')])).text, 'c 대출 가능');
        // 서울도서관·교육청 '전자책(구독형)' answer: subscription wording (CEO 2026-12-16).
        responses.set(urlFor('s'), {status: {total: 1, loaned: 23, reserved: 0, subscription: true}});
        assert.equal((await run([yes('a'), yes('s')])).text, 's 바로 읽기');
        const budget = {left: 1};
        assert.equal((await run([yes('a'), yes('c')], budget)).text, '확인한 곳은 대출 중 · 최소 대기 4명');
        assert.equal(budget.left, 0);
        assert.equal((await run([yes('a')], {left: 0})).reason, 'budget');
        // QA 12-18: the reader's own library first, in the search card's words.
        savedLibraries = [{code: 'a', name: 'a'}];
        const own = await run([yes('c'), yes('a')]);
        assert.equal(own.text, 'a 대출 중 · 대기 4명');
        assert.equal(own.also, 'c 대출 가능');
        assert.equal(own.borrowable, true);
        savedLibraries = [{code: 'c', name: 'c'}];
        const ownBudget = {left: 150};
        assert.equal((await run([yes('a'), yes('c')], ownBudget)).text, 'c 대출 가능');
        assert.equal(ownBudget.left, 149);
        savedLibraries = [{code: 'b', name: 'b'}];
        const ownOnly = await run([yes('a'), yes('b')]);
        assert.equal(ownOnly.text, 'b 대출 중 · 대기 2명');
        assert.equal(ownOnly.also, undefined);
        savedLibraries = [];
        const summary = vm.runInContext('availabilitySummary', ctx);
        const byKey = vm.runInContext('availabilityByKey', ctx);
        byKey.set('x', {state: 'unknown', reason: 'legacy'});
        assert.equal(summary([{key: 'x'}], 1), '예전에 담은 책은 여기서 바로 확인할 수 없어요. 상세 페이지에서 확인해 주세요.');
        byKey.set('y', {state: 'available'});
        assert.equal(summary([{key: 'x'}, {key: 'y'}], 70), '앞의 2권 중 1권은 지금 빌릴 수 있어요. 1권은 상세에서 확인해 주세요.');
        byKey.set('z', {state: 'unknown', reason: 'failed'});
        assert.equal(summary([{key: 'z'}], 1), '대출 상태를 확인하지 못했어요. 잠시 후 다시 시도해 주세요.');
        console.log('shelf availability wording: ok');
    })().catch(error => { console.error(error); process.exitCode = 1; });
}
console.log('frontend holdings/status/shelf-availability regression: ok');

// 2-7 "대출 가능만" (loan-filter-design 2026-12-16).
{
    const searchSource = fs.readFileSync(path.join(__dirname, '../public/static/js/search.js'), 'utf8');
    const statusSrc = fs.readFileSync(path.join(__dirname, '../public/static/js/library_status.js'), 'utf8');
    const names = ['bookKey', 'placeKey', 'holdingLibraryCount', 'holdingsLabel', 'setAvailLine', 'updateAvailLine', 'libraryLoanState', 'bookLoanState',
        'loanLibraryCount', 'loanHides', 'loanVisibleCount', 'booksByCardKey', 'setCardHoldings', 'applyLoanToCards',
        'keepLoanCardsInPlace', 'loanRenderSpan', 'noteServerPage', 'loanListOffset', 'loanMoreOnServer'];
    // A tiny results list: cards in order, hidden flags, appendChild moves a card to the end.
    function card(key) {
        const attrs = new Set();
        return {dataset: {groupKey: key}, hidden: false, label: '도서관 1곳',
            classList: {add() {}}, setAttribute(name) { attrs.add(name); }, removeAttribute(name) { attrs.delete(name); },
            hasAttribute: name => attrs.has(name),
            querySelector: () => null};
    }
    function setup(books, loanOnly) {
        const cards = books.map(book => card(book.group_key));
        const results = {cards,
            querySelectorAll: selector => selector.includes('data-loan-hidden') ? cards.filter(c => c.hasAttribute('data-loan-hidden')) : cards.slice(),
            appendChild(c) { cards.splice(cards.indexOf(c), 1); cards.push(c); }};
        const ctx = vm.createContext({window: {}, URLSearchParams, Set, Map,
            document: {getElementById: id => id === 'results' ? results : null},
            currentResults: books, filteredResults: books, renderIndex: 0, loanOnly, holdingsPending: true,
            serverPrefixKeys: new Set(), loanPageKeys: new Set(), loanTotal: null,
            fallbackShelfKey: () => ''});
        vm.runInContext(statusSrc + '\nvar loanStatus = window.SoulibLibraryStatus;\n' + names.map(name => copyFunction(searchSource, name)).join('\n'), ctx);
        return {ctx, results};
    }
    const lib = (code, loan, service_type = 'Owned') => ({code, service_type, ...(loan ? {loan} : {})});
    const free = {total: 2, loaned: 1, reserved: 0}, out = {total: 1, loaned: 1, reserved: 0}, waiting = {total: 2, loaned: 1, reserved: 3};
    const {ctx} = setup([], true);
    // One library, library_status.js availability: a free copy and nobody waiting.
    assert.equal(ctx.libraryLoanState(lib('mapo', free)), 'yes');
    assert.equal(ctx.libraryLoanState(lib('mapo', out)), 'no');
    assert.equal(ctx.libraryLoanState(lib('mapo', waiting)), 'no', 'a free copy with people waiting is not "lend now"');
    assert.equal(ctx.libraryLoanState(lib('mapo')), 'unknown', 'no numbers = unknown');
    assert.equal(ctx.libraryLoanState(lib('mapo', {total: 0, loaned: 0, reserved: 0})), 'unknown');
    assert.equal(ctx.libraryLoanState(lib('songpa_subs', null, 'Subscription')), 'yes', 'subscription reads now');
    assert.equal(ctx.libraryLoanState(lib('seoul', {total: 1, loaned: 16, reserved: 0, subscription: true})), 'yes', '서울도서관 구독형');
    assert.equal(ctx.libraryLoanState(lib('seoul', {total: 1, loaned: 16, reserved: 0})), 'unknown', 'more out than held');
    // One book.
    assert.equal(ctx.bookLoanState({libraries: [lib('a', out), lib('b', free)]}), 'yes', 'any library lending = yes');
    assert.equal(ctx.bookLoanState({libraries: [lib('a', out), lib('b', waiting)]}), 'no', 'every library gave numbers and all are out');
    assert.equal(ctx.bookLoanState({libraries: [lib('a', out), lib('b')]}), 'unknown', 'one library without numbers = unknown');
    assert.equal(ctx.bookLoanState({libraries: []}), 'unknown');
    // Unknown books are never hidden; only confirmed-out ones.
    assert.equal(ctx.loanHides({libraries: [lib('a', out), lib('b')]}), false);
    assert.equal(ctx.loanHides({libraries: [lib('a')]}), false);
    assert.equal(ctx.loanHides({libraries: [lib('a', out)]}), true);
    // Card third line (mylib-spec 1-4): the answer's numbers, the same with the switch on or off.
    vm.runInContext('holdingsPending = false', ctx);
    const wordings = () => [
        ctx.holdingsLabel({libraries: [lib('a', free), lib('b', out), lib('c', null, 'Subscription'), lib('a', free)]}),
        ctx.holdingsLabel({libraries: [lib('a', out), lib('b', waiting)]}),
        ctx.holdingsLabel({libraries: [lib('a'), lib('b', out)]})];
    assert.deepEqual(wordings(), ['대출 가능 2곳', '모두 대출 중 · 도서관 2곳', '도서관 2곳']);
    vm.runInContext('loanOnly = false', ctx);
    assert.deepEqual(wordings(), ['대출 가능 2곳', '모두 대출 중 · 도서관 2곳', '도서관 2곳'], 'switch off: wording unchanged');
    // Still arriving (2-3b): never "모두 대출 중" (a library yet to answer may lend it).
    vm.runInContext('holdingsPending = true', ctx);
    assert.equal(ctx.holdingsLabel({libraries: [lib('a', out), lib('b', waiting)]}), '도서관 2곳');
    assert.equal(ctx.holdingsLabel({libraries: [lib('a', free)]}), '대출 가능 1곳');
    vm.runInContext('holdingsPending = false', ctx);
    assert.equal(ctx.loanHides({libraries: [lib('a', out)]}), false, 'switch off: nothing hidden');

    // Turned on while libraries are still answering: loaned cards hide in place,
    // nothing else moves; later answers never hide or move a shown card, and a
    // hidden book that becomes lendable joins at the bottom.
    const books = [
        {group_key: 'A', libraries: [lib('a', free)]},
        {group_key: 'B', libraries: [lib('a', out)]},
        {group_key: 'C', libraries: [lib('a')]},
        {group_key: 'D', libraries: [lib('a', out), lib('b', waiting)]},
    ];
    const live = setup(books, false);
    vm.runInContext('loanOnly = true', live.ctx);
    live.ctx.applyLoanToCards();
    const order = () => live.results.cards.map(c => c.dataset.groupKey + (c.hidden ? '-' : '+')).join(' ');
    assert.equal(order(), 'A+ B- C+ D-', 'only confirmed-out books hide, in place; the unknown one stays');
    // A later library: B can now be borrowed; A's numbers turn worse (cannot happen, but must not hide it).
    vm.runInContext(`currentResults = [
        {group_key: 'A', libraries: [{code: 'a', service_type: 'Owned', loan: {total: 1, loaned: 1, reserved: 0}}]},
        {group_key: 'B', libraries: [{code: 'a', service_type: 'Owned', loan: {total: 1, loaned: 1, reserved: 0}}, {code: 'k', service_type: 'Owned', loan: {total: 1, loaned: 0, reserved: 0}}]},
        {group_key: 'C', libraries: [{code: 'a', service_type: 'Owned'}]},
        {group_key: 'D', libraries: [{code: 'a', service_type: 'Owned', loan: {total: 1, loaned: 1, reserved: 0}}]}]`, live.ctx);
    live.ctx.keepLoanCardsInPlace();
    assert.equal(order(), 'A+ C+ D- B+', 'shown cards keep their places; the newly lendable book joins at the bottom');
    // Off again: everything back on screen.
    vm.runInContext('loanOnly = false', live.ctx);
    live.ctx.applyLoanToCards();
    assert.equal(order(), 'A+ C+ D+ B+');

    // A page of 20 visible books skips over hidden ones.
    const many = Array.from({length: 30}, (_, i) => ({group_key: `k${i}`, libraries: [lib('a', i % 3 === 0 ? out : free)]}));
    const span = setup(many, true);
    assert.equal(span.ctx.loanRenderSpan(20), 30, '20 visible books need all 30 places when every third is out');
    assert.equal(span.ctx.loanRenderSpan(4), 6);
    // loan=1 pages start right after the lendable books already on hand.
    span.ctx.noteServerPage({page_size: 20, loan_total: 25}, many.slice(0, 20), false, true);
    assert.equal(span.ctx.loanListOffset(), 13, '20 places, 7 of them out');
    assert.equal(span.ctx.loanMoreOnServer(), true);
    span.ctx.noteServerPage({page_size: 2, loan_total: 25}, [{group_key: 'x1'}, {group_key: 'x2'}], true, false);
    assert.equal(span.ctx.loanListOffset(), 15);
    console.log('frontend loan filter regression: ok (rule, unknown kept, in-place while searching, paging)');
}

{
    // Notice copy keeps Korean words whole, so a last syllable never sits alone on a line.
    const css = fs.readFileSync(path.join(__dirname, '../public/static/css/search.css'), 'utf8');
    for (const selector of ['.detail-status-note', '.search-feedback']) {
        const rule = css.match(new RegExp(`^${selector.replace('.', '\\.')} \\{([^}]*)\\}`, 'm'));
        assert.ok(rule, `${selector} rule exists`);
        assert.match(rule[1], /word-break:\s*keep-all/, `${selector} keeps words whole`);
        assert.match(rule[1], /text-wrap:\s*pretty/, `${selector} avoids a lone last word`);
    }
    console.log('notice line breaks: ok');
}

(async () => {
    // 2-3: streamed search answer. Real helpers, fake network.
    const src = fs.readFileSync(path.join(__dirname, '../public/static/js/search.js'), 'utf8');
    const helpers = ['fallbackShelfKey', 'bookKey', 'readSearchLines', 'requestSearch']
        .map(name => (src.includes(`async function ${name}(`) ? 'async ' : '') + copyFunction(src, name)).join('\n');
    const encoder = new TextEncoder();
    const streamed = chunks => ({ok: true, body: {getReader() {
        const queue = chunks.map(text => encoder.encode(text));
        return {read: async () => queue.length ? {done: false, value: queue.shift()} : {done: true}};
    }}});
    const context = vm.createContext({SEARCH_API_ENDPOINT: '/api/live_search', SEARCH_STREAM_ORIGIN: '', TextDecoder, JSON, Error});
    vm.runInContext(helpers, context);
    const early = [];
    const final = await context.readSearchLines(streamed(['{"stage":"early","items":[{"group_key":"a"}]}\n{"sta', 'ge":"final","total":2,"items":[]}\n']), line => early.push(line));
    assert.equal(early.length, 1, 'a line split across chunks is read once');
    assert.equal(final.total, 2);
    const noFinal = await context.readSearchLines(streamed(['{"stage":"early","items":[]}\n']), () => {});
    assert.equal(noFinal, null, 'a cut stream has no final line');
    const plain = await context.readSearchLines({ok: true, text: async () => '{"stage":"final","items":[],"total":0}\n'}, () => {});
    assert.equal(plain.total, 0, 'browsers without readable streams read the whole text');

    const calls = [];
    context.fetch = async url => {
        calls.push(url);
        if (url.endsWith('&stream=1')) return streamed(['{"stage":"early","items":[{"group_key":"a"}]}\n']);
        return {ok: true, json: async () => ({total: 1, items: [{group_key: 'a'}]})};
    };
    const recovered = await context.requestSearch('query=x', null, () => {});
    assert.deepEqual(calls, ['/api/live_search?query=x&stream=1', '/api/live_search?query=x'], 'one plain retry after a cut stream');
    assert.equal(recovered.total, 1);
    // With the search server's own address set, only the streamed request goes there.
    calls.length = 0;
    context.SEARCH_STREAM_ORIGIN = 'https://soulib-test.asia-northeast3.run.app';
    await context.requestSearch('query=x', null, () => {});
    assert.deepEqual(calls, ['https://soulib-test.asia-northeast3.run.app/api/live_search?query=x&stream=1', '/api/live_search?query=x'],
        'stream goes to the search server, the retry stays on this site');
    // A blocked (not-allowed origin) or unreachable search server fails the fetch itself:
    // the search still finishes through this site.
    calls.length = 0;
    context.fetch = async url => {
        calls.push(url);
        if (url.includes('run.app')) throw new TypeError('Failed to fetch');
        return {ok: true, json: async () => ({total: 3, items: []})};
    };
    const viaSite = await context.requestSearch('query=x', null, () => {});
    assert.deepEqual(calls, ['https://soulib-test.asia-northeast3.run.app/api/live_search?query=x&stream=1', '/api/live_search?query=x']);
    assert.equal(viaSite.total, 3, 'a blocked direct request falls back to this site');
    context.SEARCH_STREAM_ORIGIN = '';
    calls.length = 0;
    context.fetch = async url => { calls.push(url); const error = new Error('aborted'); error.name = 'AbortError'; throw error; };
    await assert.rejects(context.requestSearch('query=x', null, () => {}), {name: 'AbortError'});
    assert.equal(calls.length, 1, 'a cancelled search is not retried');

    // 2-3b: progress lines reach the same handler as the early line.
    const progressLines = [];
    await context.readSearchLines(streamed(['{"stage":"early","items":[{"group_key":"a"}],"pending":[{"code":"gangnam"}]}\n',
        '{"stage":"progress","items":[{"group_key":"a"}],"pending":[]}\n{"stage":"final","items":[]}\n']), line => progressLines.push(line.stage));
    assert.deepEqual(progressLines, ['early', 'progress']);
    {
        // Waiting text: a count while many are left, names once one or two remain.
        const pendingContext = vm.createContext({});
        vm.runInContext(copyFunction(src, 'pendingLibrariesText'), pendingContext);
        const lib = (code, name) => ({code, short: name, name});
        assert.equal(pendingContext.pendingLibrariesText([lib('a', '종로'), lib('b', '중랑'), lib('c', '강남')]), '도서관 3곳 확인 중');
        assert.equal(pendingContext.pendingLibrariesText([lib('b', '중랑'), lib('c', '강남')]), '중랑·강남 확인 중');
        assert.equal(pendingContext.pendingLibrariesText([lib('c', '강남')]), '강남 확인 중');
        assert.equal(pendingContext.pendingLibrariesText([]), '확인 중');
        const subs = (code, short) => ({code, short, name: `${short} 구독`});
        assert.equal(pendingContext.pendingLibrariesText([lib('seodaemun_owned', '서대문'), subs('seodaemun_subs', '서대문')]), '서대문 확인 중', 'one district once');
        assert.equal(pendingContext.pendingLibrariesText([lib('seodaemun_owned', '서대문'), subs('seodaemun_subs', '서대문'), lib('c', '강남')]), '서대문·강남 확인 중',
            'counted by district, so two places show names');
        assert.equal(pendingContext.pendingLibrariesText([lib('a', '종로'), subs('b', '서대문'), lib('b2', '서대문'), lib('c', '강남')]), '도서관 3곳 확인 중');
        assert.doesNotMatch(src, /더 찾는 중/, 'the old wording is gone');

        // Progress: placed cards are never removed or moved; new books join at the bottom of page one only.
        const progress = vm.createContext({PAGE_SIZE: 3, Map, Set});
        vm.runInContext(['fallbackShelfKey', 'bookKey', 'addProgressResults'].map(name => copyFunction(src, name)).join('\n')
            + '\nvar currentResults = [{group_key: "a", n: 1}, {group_key: "b", n: 1}], filteredResults = [], rendered = [], shown = [];'
            + '\nfunction renderMore(options) { rendered.push(filteredResults.slice(-options.limit).map(book => book.group_key)); }'
            + '\nfunction showPendingLibraries(pending) { shown.push(pending.length); }\nfunction keepLoanCardsInPlace() {}'
            + '\nvar relabeled = [];\nfunction booksByCardKey() { return new Map(currentResults.map(book => [book.group_key, book])); }'
            + '\nvar renderedBooksByShelfKey = new Map();\nfunction fillCardFromFinal(card, book) { relabeled.push(card.dataset.groupKey); }'
            + '\nvar document = {getElementById: () => ({querySelectorAll: () => [{dataset: {groupKey: "a"}, querySelector: () => null}, {dataset: {groupKey: "b"}, querySelector: () => null}]})};', progress);
        vm.runInContext(`addProgressResults({items: [{group_key: "c"}, {group_key: "a", n: 2}, {group_key: "d"}, {group_key: "e", group_aliases: ["b"]}], pending: [{code: "x"}]})`, progress);
        const state = JSON.parse(vm.runInContext('JSON.stringify({keys: currentResults.map(b => b.group_key), a: currentResults[0].n, rendered, shown})', progress));
        assert.deepEqual(state.keys, ['a', 'b', 'c'], 'order kept, one new book fills the page, the rest wait for the final answer');
        assert.equal(state.a, 2, 'a placed card gets the newer book data');
        assert.deepEqual(state.rendered, [['c']]);
        assert.deepEqual(state.shown, [1]);
        assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify(relabeled)', progress)), ['a', 'b'],
            'placed cards take the newer data on their face (numbers, and title, publisher, cover and link together)');

        // The saved-library line starts only once no saved library is still answering.
        const saved = vm.createContext({mySavedLibraries: [{code: '', name: '강남'}, {code: 'mapo', name: '마포'}]});
        vm.runInContext(copyFunction(src, 'savedLibrariesAnswered'), saved);
        assert.equal(saved.savedLibrariesAnswered([{code: 'gangnam', short: '강남', name: '강남'}]), false);
        assert.equal(saved.savedLibrariesAnswered([{code: 'mapo', short: '마포', name: '마포'}]), false);
        assert.equal(saved.savedLibrariesAnswered([{code: 'jongno', short: '종로', name: '종로'}]), true);
        assert.equal(saved.savedLibrariesAnswered([]), true);
        const onEarly = src.slice(src.indexOf('requestSearch(params, controller.signal, page => {'), src.indexOf('if (generation !== searchGeneration) return;\n        if (data.error)'));
        assert.match(onEarly, /if \(savedLibrariesAnswered\(page\.pending\)\) startMyAvailability\(\);/);
        assert.match(copyFunction(src, 'startMyAvailability'), /recheckMyAvailability\(\)/, 'the full answer asks again cards whose saved copies changed');
        // Asked again and no answer now: the line goes back to the numbers instead of keeping a stale claim.
        const lineEl = {children: [], className: '', replaceChildren(...items) { this.children = items; },
            querySelector() { return this.children[0] || null; },
            classList: {on: false, toggle(c, v) { lineEl.classList.on = !!v; }, contains: () => lineEl.classList.on}};
        const staleCard = {dataset: {myAvailKind: 'wait', ariaBase: '책 상세로 이동', groupKey: 'k'}, attrs: {},
            querySelector: () => lineEl, setAttribute(name, value) { this.attrs[name] = value; }};
        const showContext = vm.createContext({myAvailabilityShown: new Map([['k', 'loan']]),
            document: {createElement: () => ({className: '', textContent: ''})},
            booksByCardKey: () => new Map([['k', {}]]), holdingsLabel: () => '대출 가능 3곳'});
        vm.runInContext(['setAvailLine', 'updateAvailLine', 'showMyAvailability'].map(name => copyFunction(src, name)).join('\n'), showContext);
        showContext.showMyAvailability(staleCard, null);
        assert.equal(lineEl.children[0].textContent, '대출 가능 3곳');
        assert.equal(lineEl.classList.on, false, 'numbers are grey');
        assert.equal(staleCard.dataset.myAvailKind, undefined);
        assert.equal(staleCard.attrs['aria-label'], '책 상세로 이동, 대출 가능 3곳');
        assert.equal(showContext.myAvailabilityShown.has('k'), false);
        // A saved library's answer replaces the words in place: green for 대출 가능 / 바로 읽기, grey for 대출 중.
        showContext.showMyAvailability(staleCard, {kind: 'read', text: '서대문 바로 읽기'});
        assert.deepEqual([lineEl.children[0].textContent, lineEl.classList.on], ['서대문 바로 읽기', true]);
        assert.equal(lineEl.children.length, 1, 'still one line');
        showContext.showMyAvailability(staleCard, {kind: 'loan', text: '서대문 대출 가능'});
        assert.deepEqual([lineEl.children[0].textContent, lineEl.classList.on], ['서대문 대출 가능', true]);
        showContext.showMyAvailability(staleCard, {kind: 'wait', text: '마포 대출 중 · 대기 2명'});
        assert.deepEqual([lineEl.children[0].textContent, lineEl.classList.on], ['마포 대출 중 · 대기 2명', false]);
        assert.equal(staleCard.attrs['aria-label'], '책 상세로 이동, 마포 대출 중 · 대기 2명', 'the whole line is read');
        // Numbers arriving later never overwrite a saved library's answer.
        showContext.updateAvailLine(staleCard, {});
        assert.equal(lineEl.children[0].textContent, '마포 대출 중 · 대기 2명');
    }
    assert.equal(context.bookKey({group_key: 'meta:책|가', live_detail_key: 'k'}), 'meta:책|가');
    assert.equal(context.bookKey({live_detail_key: 'k'}), 'k');
    {
        // A coauthor card shown early ('장하준') joins the final '최재천' card instead of staying twice.
        const mergeContext = vm.createContext({PAGE_SIZE: 20, Map, Set});
        vm.runInContext(['fallbackShelfKey', 'bookKey', 'mergeFinalIntoEarly'].map(name => copyFunction(src, name)).join('\n')
            + '\nvar currentResults = [], filteredResults = [], renderIndex = 0, holdingsPending = true, renderedBooksByShelfKey = new Map(), filled = [], rendered = [];'
            + '\nfunction fillCardFromFinal(card, book) { filled.push([card.dataset.groupKey, book.group_key]); }'
            + '\nfunction renderMore(options) { rendered.push(options.limit); }\nfunction keepLoanCardsInPlace() {}', mergeContext);
        const removed = [];
        const card = key => ({dataset: {groupKey: key}, remove() { removed.push(key); }, querySelector: () => null});
        const earlyCards = [card('meta:코로나사피엔스|최재천'), card('meta:코로나사피엔스|장하준'), card('meta:아몬드|손원평')];
        mergeContext.document = {getElementById: () => ({querySelectorAll: () => earlyCards})};
        mergeContext.currentResults = earlyCards.map(c => ({group_key: c.dataset.groupKey}));
        vm.runInContext('currentResults = this.currentResults', mergeContext);
        mergeContext.mergeFinalIntoEarly({items: [
            {group_key: 'meta:코로나사피엔스|최재천', group_aliases: ['meta:코로나사피엔스|장하준']},
            {group_key: 'meta:아몬드|손원평'},
        ]});
        const keys = vm.runInContext('currentResults.map(book => book.group_key)', mergeContext);
        assert.deepEqual(JSON.parse(JSON.stringify(keys)), ['meta:코로나사피엔스|최재천', 'meta:아몬드|손원평']);
        assert.deepEqual(removed, ['meta:코로나사피엔스|장하준'], 'the second early card of the same book goes away');
        assert.deepEqual(JSON.parse(JSON.stringify(vm.runInContext('rendered', mergeContext))), [], 'no book is added twice');

        // Shown early only under the alias: that card takes the final key and data.
        const lone = card('meta:코로나사피엔스|장하준');
        mergeContext.document = {getElementById: () => ({querySelectorAll: () => [lone]})};
        vm.runInContext('currentResults = [{group_key: "meta:코로나사피엔스|장하준"}]; filled = []; rendered = [];', mergeContext);
        mergeContext.mergeFinalIntoEarly({items: [{group_key: 'meta:코로나사피엔스|최재천', group_aliases: ['meta:코로나사피엔스|장하준']}]});
        assert.equal(lone.dataset.groupKey, 'meta:코로나사피엔스|최재천');
        assert.deepEqual(JSON.parse(JSON.stringify(vm.runInContext('rendered', mergeContext))), [], 'not added again at the end');

        // The merged card takes the main author's name from the final answer.
        const fillContext = vm.createContext({Map, renderedBooksByShelfKey: new Map(),
            liveDetailUrlForBook: () => '/live_book?author=x', coverImageHtml: () => '', labeled: []});
        vm.runInContext(copyFunction(src, 'fillCardFromFinal') + '\nfunction updateAvailLine(card, book) { labeled.push(book.counts.total); }', fillContext);
        const authorLine = {textContent: '장하준'};
        const filledCard = {dataset: {}, querySelector: selector => ({'.meta-author': authorLine}[selector] || null)};
        fillContext.fillCardFromFinal(filledCard, {author: '최재천', counts: {total: 17}});
        assert.equal(authorLine.textContent, '최재천');
        assert.deepEqual(fillContext.labeled, [17], 'the third line takes the final numbers');
        fillContext.fillCardFromFinal({dataset: {}, querySelector: selector => selector === '.meta-author' ? authorLine : null}, {author: '', counts: {total: 1}});
        assert.equal(authorLine.textContent, '최재천', 'an empty author never blanks the line');
        console.log('coauthor cards across early and final answers: ok');
    }
    console.log('streamed search reading: ok');
})().catch(error => { console.error(error); process.exitCode = 1; });

(async () => {
    // Blog card shelf button: shelf code loads on idle or first tap, then the
    // shared picker opens with the card's book; a failed load falls back to the book page.
    const source = fs.readFileSync(path.join(__dirname, '../public/static/js/blog_shelf.js'), 'utf8');
    function setup(loadOk) {
        const listeners = {};
        const added = [];
        const opened = [];
        const synced = [];
        const link = {href: '/books/x'};
        const button = {
            dataset: {blogShelf: '', title: '데미안', author: '헤르만 헤세', publisher: '브라운힐', image: 'c.jpg', url: '/books/x'},
            parentElement: {querySelector: () => link},
            addEventListener: (type, fn) => { button.onclick = fn; },
        };
        const window = {
            SoulibAnalytics: {blogCardIndex: card => (card === link ? 2 : 0)},
            location: {href: '/blog/a'},
            addEventListener: (type, fn) => { listeners[type] = fn; },
            setTimeout: fn => { listeners.idle = fn; },
        };
        const document = {
            readyState: 'loading',
            currentScript: {dataset: {shelfSrc: '/s.js', pickerSrc: '/p.js'}},
            querySelectorAll: () => [button],
            createElement: () => ({}),
            head: {appendChild: tag => {
                added.push(tag.src);
                setTimeout(() => {
                    if (!loadOk) return tag.onerror(new Error('blocked'));
                    if (tag.src === '/p.js') window.SoulibShelfPicker = {
                        open: (book, options) => opened.push([book, options]),
                        syncTrigger: (b, book) => synced.push(book.title),
                    };
                    tag.onload();
                }, 0);
            }},
        };
        vm.runInNewContext(source, {window, document, Promise, Array});
        return {window, listeners, added, opened, synced, button, link};
    }
    const tick = () => new Promise(resolve => setTimeout(resolve, 5));

    const page = setup(true);
    assert.deepEqual(page.added, [], 'no shelf code before the page is idle');
    page.listeners.load();
    page.listeners.idle();
    await tick(); await tick();
    assert.deepEqual(page.added, ['/s.js', '/p.js'], 'shelf storage loads before the picker');
    assert.deepEqual(page.synced, ['데미안'], 'saved state is shown once the shelf code is ready');
    page.listeners['soulib:shelf-changed']();
    assert.equal(page.synced.length, 2, 'buttons follow shelf changes');
    let prevented = false;
    page.button.onclick({preventDefault: () => { prevented = true; }});
    await tick();
    assert.ok(prevented);
    assert.deepEqual(JSON.parse(JSON.stringify(page.opened)), [[{title: '데미안', author: '헤르만 헤세', publisher: '브라운힐', image_url: 'c.jpg', live_detail_url: '/books/x'}, {analytics: {book_index: 2}}]]);
    assert.equal(page.added.length, 2, 'shelf code is loaded only once');

    const offline = setup(false);
    offline.button.onclick({preventDefault: () => {}});
    await tick(); await tick();
    assert.equal(offline.window.location.href, '/books/x', 'falls back to the book page when shelf code cannot load');
    console.log('blog shelf button: ok');
})().catch(error => { console.error(error); process.exitCode = 1; });

(async () => {
    // 2-5: saved-library availability line under search cards.
    const context = vm.createContext({window: {}, URLSearchParams, Map, Set, Promise, JSON, Number, String, Math, Array, Object, Error, Date});
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../public/static/js/library_status.js'), 'utf8'), context);
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../public/static/js/my_availability.js'), 'utf8'), context);
    const api = context.window.SoulibMyAvailability;
    const tick = () => new Promise(resolve => setImmediate(resolve));
    const kyobo = (code, short, brcd = 'b1') => ({code, short, platform_code: 'Kyobo_New', brcd});
    const saved = [{code: 'gangnam', name: '강남'}, {code: 'seodaemun_owned', name: '서대문'}];
    function harness(answers, options = {}) {
        const asked = [];
        let inFlight = 0;
        let peak = 0;
        let clock = options.clock || {t: 1000};
        const pending = [];
        const checker = api.createChecker({
            storage: options.storage || null, now: () => clock.t, maxRequests: options.maxRequests,
            fetchJson: url => {
                asked.push(url);
                inFlight += 1;
                peak = Math.max(peak, inFlight);
                const code = new URLSearchParams(url.split('?')[1]).get('library_code');
                const answer = typeof answers === 'function' ? answers(code, url) : answers[code];
                const finish = () => { inFlight -= 1; };
                if (options.hold) return new Promise((resolve, reject) => pending.push(() => {
                    finish(); answer instanceof Error ? reject(answer) : resolve(answer);
                }));
                finish();
                return answer instanceof Error ? Promise.reject(answer) : Promise.resolve(answer);
            },
        });
        return {checker, asked, peak: () => peak, pending, clock};
    }
    const run = (h, book, lib = saved) => new Promise(resolve => h.checker.check(book, lib, resolve));
    const status = (total, loaned, reserved) => ({status: {total, loaned, reserved}});

    // Available at the first saved library: one request, the second is never asked.
    let h = harness({gangnam: status(3, 2, 0), seodaemun_owned: status(1, 1, 0)});
    let result = await run(h, {title: 't', libraries: [kyobo('gangnam', '강남'), kyobo('seodaemun_owned', '서대문'), kyobo('mapo', '마포')]});
    assert.deepEqual(JSON.parse(JSON.stringify(result)), {kind: 'loan', text: '강남 대출 가능'});
    assert.equal(h.asked.length, 1);

    // Subscription: no request at all.
    h = harness({});
    const subsBook = {title: 't', libraries: [{code: 'seodaemun_subs', short: '서대문', service_type: 'Subscription'}, kyobo('gangnam', '강남')]};
    result = await run(h, subsBook, saved.concat([{code: 'seodaemun_subs', name: '서대문'}]));
    assert.equal(result.text, '서대문 바로 읽기');
    assert.equal(h.asked.length, 0);
    // 12-18 CEO: only 서대문 소장 saved still makes its 구독형 copy "내 도서관" (one library, one place).
    h = harness({gangnam: status(1, 1, 0)});
    assert.equal((await run(h, subsBook)).text, '서대문 바로 읽기');
    assert.equal(h.asked.length, 0);

    // 서울도서관·교육청 '전자책(구독형)': the answer says subscription → "바로 읽기", also when reused (CEO 2026-12-16).
    {
        const seoul = {code: 'seoul', short: '서울도서관', platform_code: 'SeoulLibrary', content_id: 'PRD1'};
        const sen = {code: 'sen_owned', short: '교육청', platform_code: 'SeoulEducation', content_id: 'N1'};
        const savedCity = [{code: 'seoul', name: '서울도서관'}, {code: 'sen_owned', name: '교육청'}];
        const subs = {status: {total: 1, loaned: 23, reserved: 0, subscription: true}};
        h = harness(() => subs);
        result = await run(h, {title: 't', libraries: [seoul]}, savedCity);
        assert.deepEqual([result.kind, result.text], ['read', '서울도서관 바로 읽기']);
        result = await run(h, {title: 't', libraries: [seoul]}, savedCity);
        assert.deepEqual([result.kind, result.text], ['read', '서울도서관 바로 읽기'], 'reused answer keeps 바로 읽기');
        assert.equal(h.asked.length, 1);
        h = harness(() => subs);
        result = await run(h, {title: 't', libraries: [sen]}, savedCity);
        assert.deepEqual([result.kind, result.text], ['read', '교육청 바로 읽기']);
        h = harness(() => status(1, 0, 0));
        result = await run(h, {title: 't', libraries: [seoul]}, savedCity);
        assert.deepEqual([result.kind, result.text], ['loan', '서울도서관 대출 가능'], 'owned copies stay 대출 가능');
    }

    // Every saved library answered and none can lend: shortest wait, or "대기 없음".
    h = harness({gangnam: status(1, 1, 4), seodaemun_owned: status(2, 2, 2)});
    result = await run(h, {title: 't', libraries: [kyobo('gangnam', '강남'), kyobo('seodaemun_owned', '서대문')]});
    assert.deepEqual([result.kind, result.text], ['wait', '서대문 대출 중 · 대기 2명'], 'named after the shortest wait');
    h = harness({gangnam: status(1, 1, 0)});
    assert.equal((await run(h, {title: 't', libraries: [kyobo('gangnam', '강남')]})).text, '강남 대출 중 · 대기 없음');
    // A free copy held for people waiting is "대출 중", as on the detail page.
    h = harness({gangnam: status(2, 1, 1)});
    assert.equal((await run(h, {title: 't', libraries: [kyobo('gangnam', '강남')]})).text, '강남 대출 중 · 대기 1명');

    // 12-18 CEO (replaces mylib-spec 2): a saved code stands for its whole library.
    // '강북 구독' saved → 강북 소장's copy is "내 도서관" too; another library is not.
    h = harness({gangbuk: status(3, 0, 0)});
    assert.equal((await run(h, {title: 't', libraries: [kyobo('gangbuk', '강북')]}, [{code: 'gangbuk_subs', name: '강북'}])).text, '강북 대출 가능');
    assert.equal(h.asked.length, 1);
    assert.equal(await run(h, {title: 't', libraries: [kyobo('gangseo', '강서')]}, [{code: 'gangbuk_subs', name: '강북'}]), null);
    // An old name-only entry still matches by name.
    assert.equal((await run(h, {title: 't', libraries: [kyobo('gangbuk', '강북')]}, [{code: '', name: '강북'}])).text, '강북 대출 가능');
    // Counted by library: 강북 소장 + 구독 = 1; an old name-only entry counts once.
    assert.equal(api.savedLibraryCount([{code: 'gangbuk', name: '강북'}, {code: 'gangbuk_subs', name: '강북'}, {code: '', name: '마포'}]), 2, '강북 소장 and 구독 are one library');
    assert.equal(api.savedLibraryCount([]), 0);

    // One saved library did not answer: never "대출 중", the line stays empty.
    h = harness({gangnam: status(1, 1, 0), seodaemun_owned: new Error('down')});
    assert.equal(await run(h, {title: 't', libraries: [kyobo('gangnam', '강남'), kyobo('seodaemun_owned', '서대문')]}), null);
    h = harness({gangnam: status(1, 1, 0)});
    assert.equal(await run(h, {title: 't', libraries: [kyobo('gangnam', '강남'), {code: 'seodaemun_owned', short: '서대문', platform_code: 'Kyobo_New'}]}), null,
        'a saved library that cannot be asked keeps the line empty');

    // Books only at libraries the reader did not save: nothing asked, nothing shown.
    h = harness({mapo: status(1, 0, 0)});
    assert.equal(await run(h, {title: 't', libraries: [kyobo('mapo', '마포')]}), null);
    assert.equal(h.asked.length, 0);
    assert.equal(await run(h, {title: 't', libraries: [kyobo('gangnam', '강남')]}, []), null, 'no saved library: off');

    // At most 3 at a time and 30 per search; over the cap the line stays empty.
    h = harness(() => status(1, 1, 0), {hold: true});
    const results = [];
    for (let i = 0; i < 20; i += 1) {
        h.checker.check({title: `t${i}`, libraries: [kyobo('gangnam', '강남', `g${i}`), kyobo('seodaemun_owned', '서대문', `s${i}`)]}, saved, r => results.push(r));
    }
    while (h.pending.length || results.length < 20) {
        await tick();
        h.pending.splice(0).forEach(release => release());
        await tick();
        if (!h.pending.length && results.length < 20) await tick();
    }
    assert.equal(h.peak(), 3);
    assert.equal(h.asked.length, 30);
    assert.equal(h.checker.requestCount(), 30);
    assert.equal(results.filter(r => r && r.kind === 'wait').length, 15);
    assert.equal(results.filter(r => r === null).length, 5);

    // Same book and library within 120 s: answered from the browser, not asked again.
    const store = new Map();
    const storage = {getItem: key => store.get(key) || null, setItem: (key, value) => store.set(key, value)};
    const clock = {t: 1000};
    h = harness({gangnam: status(1, 0, 0)}, {storage, clock});
    const book = {title: 't', libraries: [kyobo('gangnam', '강남')]};
    await run(h, book);
    h.checker.reset();
    await run(h, book);
    assert.equal(h.asked.length, 1);
    const reopened = harness({gangnam: status(1, 0, 0)}, {storage, clock});
    assert.equal((await run(reopened, book)).text, '강남 대출 가능');
    assert.equal(reopened.asked.length, 0, 'kept for the next page in this tab');
    clock.t += 121000;
    await run(reopened, book);
    assert.equal(reopened.asked.length, 1, 'asked again after 120 s');

    // A new search drops answers for the old one.
    h = harness({gangnam: status(1, 0, 0)}, {hold: true});
    let late = 'unset';
    h.checker.check(book, saved, r => { late = r; });
    await tick();
    h.checker.reset();
    h.pending.splice(0).forEach(release => release());
    await tick(); await tick();
    assert.equal(late, 'unset');

    // Search page wiring: off without saved libraries, starts after the full answer, line reserved at render.
    const searchSrc = fs.readFileSync(path.join(__dirname, '../public/static/js/search.js'), 'utf8');
    assert.match(searchSrc, /mySavedLibraries\.length > 0/);
    assert.match(searchSrc, /loadMoreBtn\.onclick = loadMoreFromServer;\n\s*startMyAvailability\(\);/, 'starts only after the search finished');
    assert.doesNotMatch(copyFunction(searchSrc, 'showEarlyResults'), /startMyAvailability/, 'never during the early answer');
    // Three-line card: the third line is always there (numbers first) and read by screen readers.
    assert.match(copyFunction(searchSrc, 'renderMore'), /<div class="meta-avail" data-my-avail>/);
    assert.doesNotMatch(copyFunction(searchSrc, 'renderMore'), /data-my-avail aria-hidden/);
    assert.doesNotMatch(copyFunction(searchSrc, 'renderMore'), /myAvailabilityEnabled\(\)/, 'the line does not depend on a saved list');
    assert.match(copyFunction(searchSrc, 'renderMore'), /observeMyAvailability\(resultsDiv\)/, 'cards from 더 보기 are asked as they come into view');

    // Fast scroll: cards the observer never saw are asked shortly after scrolling, once each.
    const fakeCard = (key, top, height = 120) => ({dataset: {groupKey: key, myAvailAsked: '1'}, getBoundingClientRect: () => ({top, bottom: top + height, height})});
    const cards = [fakeCard('passed-far', -900), fakeCard('passed-near', -300), fakeCard('on-screen', 200),
        fakeCard('below', 1200), fakeCard('hidden', 0, 0)];
    const scrolled = vm.createContext({myAvailSummary: null, window: {innerHeight: 800}, document: {documentElement: {clientHeight: 800},
        querySelectorAll: () => cards.filter(card => !card.dataset.myAvailSent)},
        currentResults: cards.map(card => ({key: card.dataset.groupKey})), bookKey: item => item.key, mySavedLibraries: [],
        myAvailabilityRunning: true, unobserved: [], checked: []});
    vm.runInContext(`const myAvailabilityObserver = {unobserve: card => unobserved.push(card.dataset.groupKey)};
        const myAvailabilityChecker = {check: book => checked.push(book.key)};
        function savedHoldingsSignature() { return ''; }
        ${copyFunction(searchSrc, 'askMyAvailability')}\n${copyFunction(searchSrc, 'askPassedMyAvailability')}
        askPassedMyAvailability(); askPassedMyAvailability(); askMyAvailability(cards[2]);`, Object.assign(scrolled, {cards}));
    assert.deepEqual(scrolled.checked, ['on-screen', 'passed-near', 'passed-far'], 'on-screen first, then passed cards; below the screen and hidden cards wait');
    assert.deepEqual(scrolled.unobserved, ['on-screen', 'passed-near', 'passed-far']);
    assert.match(copyFunction(searchSrc, 'startMyAvailability'), /addEventListener\("scroll", onMyAvailabilityScroll, \{passive: true\}\)/);
    // Checking starts (or a filter's new search starts, or 더 보기 adds cards) with the reader
    // already scrolled down: one sweep without waiting for another scroll.
    const lineCard = () => ({dataset: {}, querySelector: () => ({})});
    const startCards = [lineCard(), lineCard()];
    const started = vm.createContext({myAvailabilityRunning: true, sweeps: 0, observedCards: []});
    vm.runInContext(`const myAvailabilityObserver = {observe: card => observedCards.push(card)};
        function onMyAvailabilityScroll() { sweeps += 1; }
        ${copyFunction(searchSrc, 'observeMyAvailability')}`, started);
    started.scope = {querySelectorAll: () => startCards};
    vm.runInContext('observeMyAvailability(scope)', started);
    assert.equal(started.sweeps, 1, 'new cards on the page are swept once');
    assert.equal(started.observedCards.length, 2);
    vm.runInContext('observeMyAvailability(scope)', started);
    assert.equal(started.sweeps, 1, 'no sweep when nothing new was added');
    const startSrc = copyFunction(searchSrc, 'startMyAvailability');
    assert.ok(startSrc.indexOf('myAvailabilityRunning = true') < startSrc.indexOf('observeMyAvailability('), 'the start sweep runs with checking on');
    assert.match(copyFunction(searchSrc, 'resetFilters'), /fetchSearch\(/, 'a filter change is a new search, so it starts (and sweeps) again');
    assert.match(copyFunction(searchSrc, 'stopMyAvailability'), /removeEventListener\("scroll", onMyAvailabilityScroll\)/);

    // 종로's status check is fixed, so search cards ask it again.
    assert.equal(api.SKIP_CARD_STATUS.size, 0);
    h = harness({jongno: status(1, 0, 0)});
    assert.equal((await run(h, {title: 't', libraries: [kyobo('jongno', '종로')]}, [{code: 'jongno', name: '종로'}])).text, '종로 대출 가능');
    const yes24Url = context.window.SoulibLibraryStatus.url({code: 'jongno', platform_code: 'YES24', goods_id: '123'}, '채식주의자 - 개정판');
    assert.deepEqual(Object.fromEntries(new URLSearchParams(yes24Url.split('?')[1])), {library_code: 'jongno', goods_id: '123', title: '채식주의자 - 개정판'},
        'YES24 status checks carry the title');
    // The skip switch still works: a skipped library is never asked and never counts as answered.
    api.SKIP_CARD_STATUS.add('jongno');
    h = harness({jongno: status(1, 0, 0), gangnam: status(1, 1, 0)});
    assert.equal(await run(h, {title: 't', libraries: [kyobo('jongno', '종로')]}, [{code: 'jongno', name: '종로'}]), null);
    assert.equal(await run(h, {title: 't', libraries: [kyobo('jongno', '종로'), kyobo('gangnam', '강남')]}, [{code: 'jongno', name: '종로'}, {code: 'gangnam', name: '강남'}]), null,
        'no "대출 중" while 종로 is not asked');
    assert.deepEqual(h.asked.map(url => new URLSearchParams(url.split('?')[1]).get('library_code')), ['gangnam']);
    h = harness({gangnam: status(2, 0, 0)});
    assert.equal((await run(h, {title: 't', libraries: [kyobo('jongno', '종로'), kyobo('gangnam', '강남')]}, [{code: 'jongno', name: '종로'}, {code: 'gangnam', name: '강남'}])).text, '강남 대출 가능');
    api.SKIP_CARD_STATUS.delete('jongno');

    // Saved libraries are counted by library code (mylib-spec 2 곳 수): 서대문 소장 + 구독 = 2.
    assert.equal(api.savedLibraryCount([{code: 'seodaemun_subs', name: '서대문'}, {code: 'seodaemun_owned', name: '서대문'}, {code: 'gangnam', name: '강남'}]), 2);
    assert.equal(api.savedLibraryCount([]), 0);

    // Analytics: one my_library_available per search, sent when the full answer is in and the
    // first round of checks (cards on screen) has answered; never on leaving. Clicks one per click.
    const sent = [];
    const summary = vm.createContext({Array, myAvailability: api, mySavedLibraries: [{name: '서대문'}, {name: '서대문'}, {name: '강남'}],
        myAvailabilityShown: new Map(), myAvailSummary: null, trackSearch: (name, params) => sent.push([name, params]), callbacks: [], checkedCards: []});
    vm.runInContext(`const currentResults = [{key: 'a'}, {key: 'b'}, {key: 'c'}];
        function bookKey(book) { return book.key; }
        function savedHoldingsSignature() { return ''; }
        function showMyAvailability(card, result) { if (result) myAvailabilityShown.set(card.dataset.groupKey, result.kind); }
        const myAvailabilityChecker = {check: (book, saved, done) => { checkedCards.push(book.key); callbacks.push(done); }};
        ${copyFunction(searchSrc, 'savedLibraryCount')}\n${copyFunction(searchSrc, 'sendMyAvailabilitySummary')}\n${copyFunction(searchSrc, 'askMyAvailability')}
        const card = key => ({dataset: {groupKey: key}});`, summary);
    // Before the full answer: early checks answer, nothing is sent.
    vm.runInContext(`myAvailSummary = {done: false, seen: false, pending: 0, sent: false};
        askMyAvailability(card('a')); askMyAvailability(card('b')); myAvailSummary.seen = true; sendMyAvailabilitySummary();
        callbacks[0]({kind: 'loan'});`, summary);
    assert.equal(sent.length, 0, 'not sent while the search is still answering');
    vm.runInContext('myAvailSummary.done = true; sendMyAvailabilitySummary();', summary);
    assert.equal(sent.length, 0, 'not sent while a first-round check is still out');
    vm.runInContext(`callbacks[1]({kind: 'read'});`, summary);
    assert.equal(sent.length, 1, 'sent as the last first-round check answers');
    assert.deepEqual(JSON.parse(JSON.stringify(sent[0])), ['my_library_available', {available_count: 2, loan_count: 1, read_count: 1, library_count: 2}]);
    vm.runInContext(`askMyAvailability(card('c')); callbacks[2]({kind: 'loan'}); sendMyAvailabilitySummary();`, summary);
    assert.equal(sent.length, 1, 'once per search: later cards do not send again');
    // Full answer in, but the screen was not looked at yet: wait for the first look.
    vm.runInContext(`myAvailSummary = {done: true, seen: false, pending: 0, sent: false}; sendMyAvailabilitySummary();`, summary);
    assert.equal(sent.length, 1);
    vm.runInContext(`myAvailSummary.seen = true; sendMyAvailabilitySummary();`, summary);
    assert.equal(sent.length, 2, 'no card on screen to check: sent after the first look');
    // A check from an earlier search answering late does not count for the new one.
    vm.runInContext(`myAvailSummary = {done: true, seen: true, pending: 0, sent: false}; askMyAvailability(card('a'));
        const old = callbacks.at(-1); myAvailSummary = {done: true, seen: true, pending: 1, sent: false}; old({kind: 'loan'});`, summary);
    assert.equal(summary.myAvailSummary.pending, 1, 'a late answer from the previous search is ignored');
    const leaving = searchSrc.split('addEventListener("pagehide", ')[1].split('\n});')[0] + copyFunction(searchSrc, 'saveSearchReturn');
    assert.doesNotMatch(leaving, /trackSearch|sendMyAvailabilitySummary|sendBeacon|fetch\(/, 'leaving the page sends nothing');
    assert.equal(searchSrc.split('"pagehide"').length, 2, 'one handler for leaving');
    assert.doesNotMatch(copyFunction(searchSrc, 'stopMyAvailability'), /sendMyAvailabilitySummary/, 'a new search does not send the previous one');
    assert.match(copyFunction(searchSrc, 'stopMyAvailability'), /myAvailSummary\.pending = 0/, 'dropped checks no longer hold it back');
    const fetchSrc = copyFunction(searchSrc, 'fetchSearch');
    assert.ok(fetchSrc.indexOf('myAvailSummary = {done: false') < fetchSrc.indexOf('requestSearch('), 'each search starts a fresh summary');
    assert.ok(fetchSrc.indexOf('myAvailSummary.done = true') > fetchSrc.indexOf('trackSearch("search_result"'), 'done only after the full answer, after search_result');
    assert.match(fetchSrc, /myAvailSummary\.done = true;\s*sendMyAvailabilitySummary\(\);/);
    assert.match(copyFunction(searchSrc, 'startMyAvailability'), /myAvailSummary\.seen = true;\s*sendMyAvailabilitySummary\(\);/, 'the first observer report is the first round');
    assert.doesNotMatch(copyFunction(searchSrc, 'showMyAvailability'), /trackSearch/, 'no event per card');
    assert.match(searchSrc, /my_library_available_click", \{kind: card\.dataset\.myAvailKind, library_count: savedLibraryCount\(\)\}/);

    // Detail 내 도서관 row: one library's tiles stay together, libraries ordered by their best tile.
    const detailSrc = fs.readFileSync(path.join(__dirname, '../web/templates/live_book.html'), 'utf8');
    const sortContext = vm.createContext({window: {}, parseInt, Map, Array});
    vm.runInContext(['cardName', 'compareStatus', 'sortGroup'].map(name => copyFunction(detailSrc, name)).join('\n'), sortContext);
    const tile = (name, order, reserved = 0) => ({name, dataset: {statusOrder: String(order), reserved: String(reserved)},
        querySelector: () => ({textContent: name})});
    function sortRow(tiles, mine = true) {
        const placed = [];
        sortContext.group = {querySelectorAll: () => tiles, closest: () => (mine ? {} : null), appendChild: card => placed.push(card.name)};
        vm.runInContext('sortGroup(group)', sortContext);
        return placed;
    }
    assert.deepEqual(sortRow([tile('서대문', 0), tile('강남', 1), tile('서대문', 2)]), ['서대문', '서대문', '강남']);
    assert.deepEqual(sortRow([tile('서대문', 2, 3), tile('강남', 1), tile('서대문', 2, 1)]), ['강남', '서대문', '서대문']);
    assert.deepEqual(sortRow([tile('서대문', 0), tile('강남', 1), tile('서대문', 2)], false), ['서대문', '강남', '서대문'], 'other groups keep status order');
    console.log('my library availability line: ok');
})().catch(error => { console.error(error); process.exitCode = 1; });

// 2026-12-16 (2-7 QA): 서울도서관 '전자책(구독형)' reads now on the book page; more out than held shows "check the library".
{
    const detailSrc = fs.readFileSync(path.join(__dirname, '../web/templates/live_book.html'), 'utf8');
    async function tileFor(status) {
        const holder = {textContent: '확인 중', classList: {add() {}, remove() {}}, removeAttribute() {}};
        const card = {dataset: {serviceType: 'Owned'}, kind: null, querySelector: () => holder};
        const ctx = vm.createContext({Error, Number, Math,
            TEXT: {subscription: '구독형', checkLibrary: '도서관에서 확인'},
            statusUrl: () => '/api/seoul_status?content_id=PRD1', requestStatus: async () => ({status}),
            setStatusText: (h, text) => { h.textContent = text; },
            applyKind: (c, kind) => { c.kind = kind; }});
        vm.runInContext(['formatAvailability', 'fetchStatus'].map(name => (name === 'fetchStatus' ? 'async ' : '') + copyFunction(detailSrc, name)).join('\n'), ctx);
        await ctx.fetchStatus(card);
        return [holder.textContent, card.kind];
    }
    (async () => {
        assert.deepEqual(await tileFor({total: 1, loaned: 23, reserved: 0, subscription: true}), ['구독형', 'available']);
        assert.deepEqual(await tileFor({total: 1, loaned: 13, reserved: 0}), ['도서관에서 확인', 'unknown']);
        assert.deepEqual(await tileFor({total: 1, loaned: 1, reserved: 0}), ['대출 중', 'reservable']);
        console.log('book page 구독형 / unclear counts: ok');
    })().catch(error => { console.error(error); process.exitCode = 1; });
}

// 2026-12-15: book page holdings block folds past three lines into "외 N곳", names stay in the page.
{
    const holdingsSrc = fs.readFileSync(path.join(__dirname, '../web/templates/live_book.html'), 'utf8');
    function fold(itemCount, perLine, cityWide = []) {
        const items = Array.from({length: itemCount}, (_, i) => {
            const classes = new Set();
            const name = cityWide[i - (itemCount - cityWide.length)];
            return {classList: {add: c => classes.add(c), remove: c => classes.delete(c)}, classes,
                    dataset: name ? {holdingsName: name} : {}};
        });
        const more = {hidden: true, textContent: ''};
        const names = {
            querySelectorAll: () => items,
            querySelector: () => more,
            get scrollHeight() {
                const shown = items.filter(item => !item.classes.has('is-folded')).length + (more.hidden ? 0 : 1);
                return Math.ceil(shown / perLine) * 20;
            },
        };
        const ctx = vm.createContext({
            document: {querySelector: () => names},
            getComputedStyle: () => ({lineHeight: '20px'}),
            Array, parseFloat,
        });
        vm.runInContext(copyFunction(holdingsSrc, 'foldHoldings') + '\nfoldHoldings();', ctx);
        return {folded: items.filter(item => item.classes.has('is-folded')).length, more};
    }
    let result = fold(9, 4);
    assert.equal(result.folded, 0, 'three lines or fewer stay open');
    assert.equal(result.more.hidden, true);
    result = fold(16, 4);
    assert.equal(result.folded, 5, 'room is kept for the "외 N곳" label');
    assert.equal(result.more.textContent, ' 외 5개 구');
    assert.equal(result.more.hidden, false);
    result = fold(24, 4, ['서울도서관', '서울시교육청']);
    assert.equal(result.more.textContent, ' 외 11개 구와 서울도서관·서울시교육청', 'city-wide libraries keep their names');
    // Failure keeps the recorded holdings and puts the note under them.
    assert.match(holdingsSrc, /const holdingsBlock = placeholder && placeholder\.querySelector\("\[data-book-holdings\]"\)/);
    assert.match(holdingsSrc, /실시간 소장 정보를 불러오지 못했어요\./);
    console.log('book holdings block: ok');
}

{
    // Bottom menu and 더보기 rows (design phase 2 ①): tab or row name plus the page kind, nothing else.
    const navPage = page('https://www.soulib.kr/blog/some-post?q=PRIVATE', '');
    const tap = (selector, dataset) => navPage.listeners.click({defaultPrevented: false,
        target: {closest: s => s === selector ? {dataset, href: 'https://www.soulib.kr/x'} : null}});
    tap('.bottom-nav a[data-nav-tab]', {navTab: 'libraries'});
    let sent = navPage.events.at(-1);
    assert.equal(sent[1], 'nav_tab_click');
    assert.equal(sent[2].tab, 'libraries');
    assert.equal(sent[2].from_page, 'blog');
    assert(!JSON.stringify(sent).includes('PRIVATE'));
    tap('.bottom-nav a[data-nav-tab]', {navTab: 'somewhere-else'});
    assert.equal(navPage.events.at(-1)[2].tab, 'home', 'unknown tabs fold into a fixed value');
    const morePage = page('https://www.soulib.kr/more', '');
    morePage.listeners.click({defaultPrevented: false,
        target: {closest: s => s === 'a[data-more-item]' ? {dataset: {moreItem: 'reports'}} : null}});
    sent = morePage.events.at(-1);
    assert.deepEqual([sent[1], sent[2].more_item, sent[2].from_page, sent[2].page_location], ['more_item_click', 'reports', 'more', 'https://www.soulib.kr/more']);
    const before = morePage.events.length;
    morePage.listeners.auxclick({button: 1, defaultPrevented: false,
        target: {closest: s => s === 'a[data-more-item]' ? {dataset: {moreItem: 'blog'}} : null}});
    assert.equal(morePage.events.length, before, 'middle-button opens are not counted as menu taps');
    console.log('nav tabs and more rows: ok');
}

{
    // Notice-box text buttons: a fixed action name and the page kind, never the search words or address.
    const searchPage = page('https://www.soulib.kr/search?q=PRIVATE&libraries=nowon', '');
    for (const action of ['set_library', 'change_library', 'show_all', 'retry', 'clear_filter', 'show_on_loan']) {
        searchPage.analytics.track('notice_action_click', {action, search_term: 'PRIVATE'});
        const sent = searchPage.events.at(-1);
        assert.deepEqual([sent[1], sent[2].action, sent[2].from_page], ['notice_action_click', action, 'search']);
        assert(!JSON.stringify(sent).includes('PRIVATE'), 'no search words or query in the event');
    }
    searchPage.analytics.track('notice_action_click', {action: 'something_else'});
    assert.equal(searchPage.events.at(-1)[2].action, 'retry', 'unknown actions fold into a fixed value');
    const searchSrc = fs.readFileSync(path.join(__dirname, '../public/static/js/search.js'), 'utf8');
    for (const action of ['set_library', 'change_library', 'show_all', 'retry', 'clear_filter', 'show_on_loan']) {
        assert.match(searchSrc, new RegExp(`"${action}"`), `search.js sends ${action}`);
    }
    console.log('notice action event: ok');
}
