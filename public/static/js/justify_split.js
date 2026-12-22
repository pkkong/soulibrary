/* Justified reading text without wide letter gaps.
 *
 * Body text is justified and words are kept whole (word-break: keep-all). When the next word is
 * long and does not fit, the browser spreads all the leftover room between the letters of the
 * line before it (5px between letters at 375, blog 12-23). Only on such a line, the next word is
 * split between two Hangul syllables, as Korean books are set, so its first part fills the line.
 * The split is an invisible line-break opportunity (<wbr>): no hyphen or space is added, so copied
 * text, screen readers and the page source read exactly as before. Every line stays justified.
 *
 * Never split: words of 3 syllables or fewer, words with digits or Latin letters, text kept
 * together on purpose (white-space: nowrap), and splits that leave one syllable on either side.
 * Splits fall only between two Hangul syllables, so no bracket, quote or punctuation is moved.
 */
(function () {
  'use strict';

  var SELECTOR = '.blog-body p, .blog-body li, .book-story-body p';
  var LOOSE_EM = 0.12; // extra space per letter above this reads as a gap (about 2px at 17px)
  var MARK = 'data-justify-split';
  var HANGUL = /[\uAC00-\uD7A3]/;
  var NO_SPLIT = /[0-9A-Za-z\uFF10-\uFF19\uFF21-\uFF3A\uFF41-\uFF5A]/;
  var SPACE = /\s/;

  function chars(el) {
    var list = [];
    var walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    var range = document.createRange();
    var node;
    while ((node = walker.nextNode())) {
      for (var i = 0; i < node.length; i++) {
        range.setStart(node, i);
        range.setEnd(node, i + 1);
        var box = range.getClientRects()[0];
        list.push({ node: node, offset: i, ch: node.data[i], box: box && box.width ? box : null });
      }
    }
    return list;
  }

  // Lines as ranges of indexes into chars(); characters without a box (collapsed spaces) are skipped.
  function lines(list) {
    var result = [];
    list.forEach(function (c, index) {
      if (!c.box) return;
      var line = result[result.length - 1];
      if (line && Math.abs(line.top - c.box.top) < c.box.height / 2) {
        line.right = Math.max(line.right, c.box.right);
        line.count++;
        line.end = index;
      } else {
        result.push({ top: c.box.top, left: c.box.left, right: c.box.right, count: 1, start: index, end: index });
      }
    });
    return result;
  }

  function naturalWidths(el) {
    var copy = el.cloneNode(true);
    copy.style.cssText = 'position:absolute;visibility:hidden;text-align:left;text-align-last:auto;width:' +
      el.getBoundingClientRect().width + 'px';
    el.parentNode.insertBefore(copy, el);
    var widths = lines(chars(copy)).map(function (line) { return line.right - line.left; });
    copy.remove();
    return widths;
  }

  function looseLine(el, limit, from) {
    var list = chars(el);
    var shown = lines(list);
    var natural = naturalWidths(el);
    for (var i = from; i < shown.length - 1 && i < natural.length; i++) {
      var extra = (shown[i].right - shown[i].left) - natural[i];
      if (extra / Math.max(1, shown[i].count - 1) > limit) {
        return { index: i, extra: extra / Math.max(1, shown[i].count - 1), list: list, line: shown[i], next: shown[i + 1] };
      }
    }
    return null;
  }

  function keptTogether(c) {
    var parent = c.node.parentElement;
    return parent && getComputedStyle(parent).whiteSpace.indexOf('nowrap') === 0;
  }

  // Indexes (into list) where the word that opens the next line may be split, longest first part first.
  function splitPoints(list, next) {
    var word = [];
    for (var i = next.start; i < list.length && !SPACE.test(list[i].ch); i++) word.push(i);
    var hangul = word.filter(function (index) { return HANGUL.test(list[index].ch); }).length;
    if (hangul < 4) return [];
    for (var w = 0; w < word.length; w++) {
      var c = list[word[w]];
      if (NO_SPLIT.test(c.ch) || keptTogether(c)) return [];
    }
    var points = [];
    var seen = 0; // Hangul syllables before position k
    var counts = word.map(function (index) { return (seen += HANGUL.test(list[index].ch) ? 1 : 0); });
    for (var k = word.length - 1; k >= 1; k--) {
      var before = list[word[k - 1]].ch;
      var after = list[word[k]].ch;
      var head = counts[k - 1];
      if (HANGUL.test(before) && HANGUL.test(after) && head >= 2 && hangul - head >= 2) points.push(word[k]);
    }
    return points;
  }

  function top(c) {
    var range = document.createRange();
    range.setStart(c.node, c.offset);
    range.setEnd(c.node, c.offset + 1);
    var box = range.getClientRects()[0];
    return box ? box.top : null;
  }

  function insertBreak(c) {
    var node = c.offset > 0 ? c.node.splitText(c.offset) : c.node;
    var mark = document.createElement('wbr');
    mark.setAttribute(MARK, '');
    node.parentNode.insertBefore(mark, node);
    return mark;
  }

  function reset(el) {
    el.querySelectorAll('wbr[' + MARK + ']').forEach(function (mark) { mark.remove(); });
    el.normalize();
  }

  // Returns {split, left}: lines split and loose lines that could not be split (left justified).
  function fit(el) {
    var style = getComputedStyle(el);
    if (style.textAlign !== 'justify') return { split: 0, left: 0, lines: 0 };
    var limit = parseFloat(style.fontSize) * LOOSE_EM;
    var from = 0; // lines above this one are done; a split only changes the lines below it
    var split = 0;
    var left = 0;
    var best;
    for (var guard = 0; guard < 200; guard++) {
      var loose = looseLine(el, limit, from);
      if (!loose) break;
      best = null;
      var points = splitPoints(loose.list, loose.next);
      for (var p = 0; p < points.length && !best; p++) {
        var mark = insertBreak(loose.list[points[p]]);
        // The first part must now sit on the loose line; otherwise this split does not help.
        var lineTop = top(loose.list[loose.line.start]);
        var partTop = top(loose.list[points[p] - 1]);
        if (lineTop !== null && partTop !== null && Math.abs(partTop - lineTop) < 2) {
          best = mark;
          split++;
        } else {
          // Shorter splits come earlier in the text, so the measured characters stay valid.
          mark.remove();
        }
      }
      from = loose.index + 1; // one split per line at most
    }
    // Lines still looser than the limit stay justified as they are.
    var list = chars(el);
    var shown = lines(list);
    var natural = naturalWidths(el);
    for (var i = 0; i < shown.length - 1 && i < natural.length; i++) {
      if (((shown[i].right - shown[i].left) - natural[i]) / Math.max(1, shown[i].count - 1) > limit) left++;
    }
    return { split: split, left: left, lines: Math.max(0, shown.length - 1) };
  }

  function run() {
    var split = 0;
    var left = 0;
    var total = 0;
    document.querySelectorAll(SELECTOR).forEach(function (el) {
      reset(el);
      var result = fit(el);
      split += result.split;
      left += result.left;
      total += result.lines;
    });
    // split lines / loose lines left / justified lines in all (last lines excluded)
    document.documentElement.setAttribute('data-justify-split', split + '/' + left + '/' + total);
  }

  var first = document.querySelector(SELECTOR);
  var lastWidth = -1;
  var timer = 0;
  function schedule(now) {
    var width = first && first.getBoundingClientRect().width;
    if (!width || width === lastWidth) return;
    lastWidth = width;
    clearTimeout(timer);
    if (now === true) run(); else timer = setTimeout(run, 120);
  }

  window.SoulibJustifySplit = { run: run, fit: fit, reset: reset };
  if (!first) return;
  // Run once right away (deferred scripts run before first paint in most loads), again only if the
  // web font was still loading, then whenever the text column changes width.
  schedule(true);
  if (document.fonts && document.fonts.status === 'loading') {
    document.fonts.ready.then(function () { lastWidth = -1; schedule(true); });
  }
  if (window.ResizeObserver) new ResizeObserver(schedule).observe(first);
  window.addEventListener('resize', schedule);
})();
