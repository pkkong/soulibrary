/* Justified reading text without wide letter gaps.
 *
 * Body text is justified and words are never split (word-break: keep-all). When the next word is
 * long and does not fit, the browser spreads all the leftover room between the letters of the line
 * before it: at 375px or 200% zoom that reached 5px between letters (blog, 12-23).
 * Such a line instead gets at most MAX_EM of extra space per letter and ends where it ends, like
 * the last line of a paragraph. Every other line stays fully justified. Nothing changes the words.
 */
(function () {
  'use strict';

  var SELECTOR = '.blog-body p, .blog-body li, .book-story-body p';
  var MAX_EM = 0.12; // about 2px at 17px: the loosest line the eye still reads as even
  var MARK = 'data-justify-cap';

  function lineBoxes(el) {
    var lines = [];
    var walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    var range = document.createRange();
    var node;
    while ((node = walker.nextNode())) {
      for (var i = 0; i < node.length; i++) {
        range.setStart(node, i);
        range.setEnd(node, i + 1);
        var box = range.getClientRects()[0];
        if (!box || !box.width) continue;
        var line = lines[lines.length - 1];
        if (line && Math.abs(line.top - box.top) < box.height / 2) {
          line.right = Math.max(line.right, box.right);
          line.count++;
          line.last = { node: node, offset: i };
        } else {
          lines.push({ top: box.top, left: box.left, right: box.right, count: 1,
            first: { node: node, offset: i }, last: { node: node, offset: i } });
        }
      }
    }
    return lines;
  }

  function naturalLines(el) {
    var copy = el.cloneNode(true);
    copy.style.cssText = 'position:absolute;visibility:hidden;text-align:left;text-align-last:auto;width:' +
      el.getBoundingClientRect().width + 'px';
    el.parentNode.insertBefore(copy, el);
    var lines = lineBoxes(copy);
    copy.remove();
    return lines;
  }

  function textNodesBetween(el, first, last) {
    var nodes = [];
    var walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    var node;
    var inside = false;
    while ((node = walker.nextNode())) {
      if (node === first.node) inside = true;
      if (inside) nodes.push(node);
      if (node === last.node) break;
    }
    return nodes;
  }

  function loosenLine(el, line, spacing) {
    var nodes = textNodesBetween(el, line.first, line.last);
    var lastSpan = null;
    nodes.forEach(function (node) {
      var start = node === line.first.node ? line.first.offset : 0;
      var end = node === line.last.node ? line.last.offset + 1 : node.length;
      if (end < node.length) node.splitText(end);
      if (start > 0) node = node.splitText(start);
      var span = document.createElement('span');
      span.setAttribute(MARK, '');
      span.style.letterSpacing = spacing + 'px';
      node.parentNode.insertBefore(span, node);
      span.appendChild(node);
      lastSpan = span;
    });
    if (!lastSpan) return;
    var end = document.createElement('br');
    end.setAttribute(MARK, '');
    lastSpan.parentNode.insertBefore(end, lastSpan.nextSibling);
  }

  function reset(el) {
    el.querySelectorAll('br[' + MARK + ']').forEach(function (br) { br.remove(); });
    el.querySelectorAll('span[' + MARK + ']').forEach(function (span) {
      while (span.firstChild) span.parentNode.insertBefore(span.firstChild, span);
      span.remove();
    });
    el.normalize();
  }

  function cap(el) {
    var style = getComputedStyle(el);
    if (style.textAlign !== 'justify') return 0;
    var limit = parseFloat(style.fontSize) * MAX_EM;
    var fixed = 0;
    for (var guard = 0; guard < 40; guard++) {
      var shown = lineBoxes(el);
      var natural = naturalLines(el);
      var loose = null;
      for (var i = 0; i < shown.length - 1 && i < natural.length; i++) {
        var gaps = Math.max(1, shown[i].count - 1);
        var extra = (shown[i].right - shown[i].left) - (natural[i].right - natural[i].left);
        if (extra / gaps > limit) { loose = shown[i]; break; }
      }
      if (!loose) break;
      loosenLine(el, loose, limit);
      fixed++;
    }
    return fixed;
  }

  function run() {
    var total = 0;
    document.querySelectorAll(SELECTOR).forEach(function (el) {
      reset(el);
      total += cap(el);
    });
    document.documentElement.setAttribute('data-justify-capped', String(total));
  }

  // Line breaks change with the text column's width (rotation, zoom, window size): redo them then.
  var first = document.querySelector(SELECTOR);
  var lastWidth = -1;
  var timer = 0;
  function schedule() {
    var width = first && first.getBoundingClientRect().width;
    if (!width || width === lastWidth) return;
    lastWidth = width;
    clearTimeout(timer);
    timer = setTimeout(run, 120);
  }

  window.SoulibJustifyCap = { run: run, cap: cap, reset: reset };
  if (!first) return;
  var start = function () {
    schedule();
    if (window.ResizeObserver) new ResizeObserver(schedule).observe(first);
    window.addEventListener('resize', schedule);
  };
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(start); else start();
})();
