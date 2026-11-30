/* Site script: name search, record filters and paging, the A to Z filter, and small-company pages.
   No dependencies. Every feature is an enhancement over HTML that already works. */
(function () {
  'use strict';
  var STEP = 25;
  function $(s, r) { return (r || document).querySelector(s); }
  function $$(s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); }
  function el(tag, text, parent, cls) {
    var e = document.createElement(tag);
    if (text != null) e.textContent = text;
    if (cls) e.className = cls;
    if (parent) parent.appendChild(e);
    return e;
  }
  function key(s) { return String(s).normalize('NFKD').toLowerCase().replace(/[^a-z0-9]/g, ''); }
  function num(n) { return Number(n).toLocaleString('en-US'); }
  function money(v) { return v == null ? '' : '$' + Number(v).toLocaleString('en-US', { maximumFractionDigits: 2 }); }
  /* Soften an ALL-CAPS registry name for display, as site.nice_name does for the pages. */
  var KEEP_LOWER = 'and of the for de du la le von van plc'.split(' '), KEEP_UPPER = 'llc lp llp usa us na ii iii iv lllp pllc'.split(' '),
    SHORT_WORDS = ('inc co the and of for new oil gas air sun dow big red one two sea bay ltd van von del los las san old all tri pet tea ' +
      'ice sky car bus box can pan pro eco bio tex mid tin day son st mt ft de la le el du plc at on in by to up').split(' ');
  function capWord(p) {
    var l = p.toLowerCase();
    if (l.indexOf('mc') === 0 && p.length > 3) return 'Mc' + p.charAt(2).toUpperCase() + p.slice(3).toLowerCase();
    return p.charAt(0).toUpperCase() + p.slice(1).toLowerCase();
  }
  function niceTok(tok, first) {
    var core = tok.replace(/^[.,()"]+|[.,()"]+$/g, ''), low = core.toLowerCase();
    if (!core || /[\d&.]/.test(core) || KEEP_UPPER.indexOf(low) >= 0) return tok;
    if (KEEP_LOWER.indexOf(low) >= 0 && !first) return tok.toLowerCase();
    if (core.length <= 3 && SHORT_WORDS.indexOf(low) < 0) return tok;
    var pieces = tok.split(/([-\/'])/), out = '';
    pieces.forEach(function (p, i) {
      if (p === '-' || p === '/' || p === "'") out += p;
      else if (i >= 2 && pieces[i - 1] === "'" && p.replace(/^[.,()]+|[.,()]+$/g, '').length === 1) out += p.toLowerCase();
      else out += capWord(p);
    });
    return out;
  }
  function niceName(n) {
    n = n || '';
    if (n !== n.toUpperCase() || !/[A-Z]{2}/.test(n)) return n;
    return n.split(' ').map(function (t, i) { return niceTok(t, i === 0); }).join(' ');
  }
  function getJSON(u) { return fetch(u).then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); }); }

  /* ---- phone menu: the links stay in the page without JavaScript; with it they fold behind a button ---- */
  var menuBtn = $('[data-menu-button]'), nav = menuBtn && menuBtn.closest('.nav');
  if (menuBtn && nav) {
    var menu = document.getElementById(menuBtn.getAttribute('aria-controls'));
    var setMenu = function (open) { nav.classList.toggle('open', open); menuBtn.setAttribute('aria-expanded', open ? 'true' : 'false'); };
    nav.classList.add('has-menu');
    menuBtn.hidden = false;
    menuBtn.addEventListener('click', function () { setMenu(menuBtn.getAttribute('aria-expanded') !== 'true'); });
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape' && nav.classList.contains('open')) { setMenu(false); menuBtn.focus(); }
    });
    document.addEventListener('click', function (ev) { if (nav.classList.contains('open') && !nav.contains(ev.target)) setMenu(false); });
    if (menu) $$('a', menu).forEach(function (a) { a.addEventListener('click', function () { setMenu(false); }); });
  }

  var phone = window.matchMedia('(max-width: 980px)');

  /* ---- phones: long secondary blocks start folded; the full content stays in the page ---- */
  if (phone.matches) $$('details[data-fold-phone]').forEach(function (d) { d.open = false; });
  $$('[data-fold-list]').forEach(function (list) {
    var items = $$('li', list), SHOW = 8;
    if (items.length <= SHOW + 2) return;
    var wrap = el('p', null, null, 'fold-more'), b = el('button', 'Show all ' + num(items.length) + ' family members', wrap, 'box mist');
    b.type = 'button'; b.setAttribute('aria-expanded', 'false');
    list.parentNode.insertBefore(wrap, list.nextSibling);
    list.classList.add('folded');
    var unfold = function () { list.classList.remove('folded'); wrap.hidden = true; b.setAttribute('aria-expanded', 'true'); };
    b.addEventListener('click', unfold);
    var toMember = function () { var t = location.hash && document.getElementById(location.hash.slice(1)); if (t && list.contains(t)) { unfold(); t.scrollIntoView(); } };
    window.addEventListener('hashchange', toMember);
    toMember();
  });

  /* ---- company page: section bar (phones), marking the section in view ---- */
  var jump = $('[data-jump]');
  if (jump) {
    var jl = $$('a[href^="#h-"]', jump), heads = jl.map(function (a) { return document.getElementById(a.getAttribute('href').slice(1)); });
    var mark = function () {
      var y = jump.getBoundingClientRect().bottom + 8, cur = -1;
      heads.forEach(function (h, i) { if (h && h.closest('section').getBoundingClientRect().top <= y) cur = i; });
      jl.forEach(function (a, i) { if (i === cur) a.setAttribute('aria-current', 'location'); else a.removeAttribute('aria-current'); });
      var on = jl[cur];
      if (on && jump.scrollWidth > jump.clientWidth) jump.scrollLeft = Math.max(0, on.offsetLeft - 16);
    };
    var ticking = false;
    window.addEventListener('scroll', function () { if (!ticking) { ticking = true; requestAnimationFrame(function () { ticking = false; mark(); }); } }, { passive: true });
    mark();
  }

  /* ---- long pages on phones: a back-to-top button once the reader is far down ---- */
  if (!jump) {
    var topBtn = el('a', null, document.body, 'to-top');
    topBtn.href = '#top'; topBtn.hidden = true;
    el('span', '\u2191', topBtn).setAttribute('aria-hidden', 'true');
    topBtn.appendChild(document.createTextNode(' Top'));
    var topTick = false;
    window.addEventListener('scroll', function () {
      if (topTick) return; topTick = true;
      requestAnimationFrame(function () { topTick = false; topBtn.hidden = window.scrollY < 2.5 * window.innerHeight; });
    }, { passive: true });
  }
  $$('a[href="#top"]').forEach(function (a) {
    a.addEventListener('click', function (ev) {
      ev.preventDefault(); window.scrollTo(0, 0);
      var f = $('.brand'); if (f) f.focus({ preventScroll: true });
    });
  });

  /* ---- shorter search hint where the box is narrow ---- */
  if (window.matchMedia('(max-width: 640px)').matches)
    $$('[data-search] input[data-ph-short]').forEach(function (i) { i.placeholder = i.getAttribute('data-ph-short'); });

  /* ---- tables wider than the screen scroll inside their box; say so ---- */
  var markWide = function () {
    $$('.scroll').forEach(function (box) {
      var wide = box.scrollWidth > box.clientWidth + 1, hint = box.previousElementSibling;
      var has = hint && hint.classList.contains('scroll-hint');
      box.classList.toggle('wide', wide);
      if (wide && !has) box.parentNode.insertBefore(el('p', 'Scroll sideways to see every column.', null, 'scroll-hint small muted'), box);
      else if (has) hint.hidden = !wide;
    });
  };
  var wideTimer;
  var markWideSoon = function () { clearTimeout(wideTimer); wideTimer = setTimeout(markWide, 150); };
  markWide();
  window.addEventListener('resize', markWideSoon);
  document.addEventListener('click', markWideSoon);

  /* ---- search ---- */
  var manifest;
  function shardFor(q) {
    return (manifest ? Promise.resolve(manifest) : getJSON('/search/manifest.json').then(function (j) { return manifest = j; }))
      .then(function (man) {
        for (var n = Math.min(q.length, man.max_prefix); n > 0; n--)
          if (man.shards.indexOf(q.slice(0, n)) >= 0) return getJSON('/search/' + q.slice(0, n) + '.json');
        return [];
      });
  }
  var cmpHost = $('[data-compare]');
  function picked() {
    return (new URLSearchParams(location.search).get('c') || '').split(',').filter(function (x) { return /^[a-z0-9][a-z0-9_-]*$/.test(x); }).slice(0, 3);
  }
  function compareUrl(list) { return '/compare/' + (list.length ? '?c=' + list.join(',') : ''); }
  function companyUrl(e) {
    if (cmpHost) {
      var list = picked().filter(function (x) { return x !== e[1]; });
      if (list.length >= 3) list.pop();
      return compareUrl(list.concat([e[1]]));
    }
    return e[2] === 'page' ? '/c/' + e[1] + '/' : '/t/?s=' + encodeURIComponent(e[1]);
  }
  $$('[data-search]').forEach(function (form) {
    var box = $('input', form), list = document.getElementById(box.id + '-r'), status = document.getElementById(box.id + '-s');
    var timer, first = null;
    function clear() { list.textContent = ''; list.hidden = true; first = null; }
    function find() {
      var q = key(box.value);
      if (q.length < 2) { clear(); status.textContent = ''; return; }
      shardFor(q).then(function (rows) {
        if (key(box.value) !== q) return;
        var seen = {}, hits = rows.filter(function (e) { return key(e[0]).indexOf(q) === 0; }).filter(function (e) {
          var k = e[0] + '|' + e[1]; if (seen[k]) return false; seen[k] = 1; return true;
        });
        /* One row per company family: several member names can match the same family page. The family
           is named after its parent when the parent's own name is in the shard (its key is the slug's). */
        var n = function (e) { return e.length > 4 ? e[4] : e[3]; };   // [4] records_confirmed, [3] record_count
        var fams = {}, order = [];
        hits.forEach(function (e) {
          var f = fams[e[1]];
          if (!f) { f = fams[e[1]] = { e: e, names: [] }; order.push(f); }
          f.names.push(e[0]);
        });
        rows.forEach(function (e) { if (fams[e[1]] && key(e[0]) === key(e[1])) fams[e[1]].parent = e[0]; });
        order.sort(function (a, b) { return n(b.e) - n(a.e) || (a.e[0] < b.e[0] ? -1 : 1); });
        list.textContent = '';
        order.slice(0, 30).forEach(function (f) {
          var a = el('a', null, el('li', null, list)), main = el('span', null, a, 'r-name');
          a.href = companyUrl(f.e);
          var head = f.parent || f.names[0];
          el('span', niceName(head), main);
          var other = f.names.filter(function (x) { return x !== head; });
          if (other.length) el('span', (f.parent ? 'Family also includes ' : 'Also ') + niceName(other[0]) + (other.length > 1 ? ' and ' + (other.length - 1) + ' more matching names' : ''), main, 'r-sub');
          el('span', num(n(f.e)) + (n(f.e) === 1 ? ' record' : ' records'), a, 'v');
        });
        if (!order.length) el('li', 'No company name starts with that. Try the first word of the legal name, or browse the company list.', list, 'none');
        first = order.length ? order[0].e : null;
        list.hidden = false;
        status.textContent = order.length ? order.length + (order.length === 1 ? ' company family found.' : ' company families found.') : 'No companies found.';
      }).catch(function () {
        list.textContent = '';
        el('li', 'Search could not be loaded. Check your connection and try again.', list, 'none');
        list.hidden = false;
      });
    }
    box.addEventListener('input', function () { clearTimeout(timer); timer = setTimeout(find, 120); });
    box.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') { box.value = ''; clear(); }
      if (ev.key === 'ArrowDown') { var a = $('a', list); if (a) { ev.preventDefault(); a.focus(); } }
    });
    list.addEventListener('keydown', function (ev) {
      var links = $$('a', list), i = links.indexOf(document.activeElement);
      if (ev.key === 'ArrowDown' && i < links.length - 1) { ev.preventDefault(); links[i + 1].focus(); }
      if (ev.key === 'ArrowUp') { ev.preventDefault(); (i > 0 ? links[i - 1] : box).focus(); }
      if (ev.key === 'Escape') { box.focus(); clear(); }
    });
    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      if (first) location.href = companyUrl(first); else find();
    });
    var given = new URLSearchParams(location.search).get('q');
    if (given && !box.value) { box.value = given; find(); }
  });
  if (location.hash === '#search') { var sb = $('[data-search] input'); if (sb) sb.focus({ preventScroll: false }); }

  /* ---- record table: filters and paging ---- */
  function setupRecords(table) {
    var id = table.id, rows = $$('tbody tr', table), filters = $('[data-filters="' + id + '"]'),
      more = $('[data-more="' + id + '"]'), count = $('[data-count="' + id + '"]'), limit = STEP, test = function () { return true; },
      order = $('[data-order="' + id + '"]'), body = $('tbody', table);
    if (rows.length <= STEP && !filters) return;
    rows.forEach(function (tr, i) { tr.setAttribute('data-i', i); });
    /* The chosen filter and order live in the address (replaceState), so reload, back and a shared link keep them. */
    var params = new URLSearchParams(location.search);
    function save() {
      var q = new URLSearchParams(location.search), f = filters && $('button[aria-pressed="true"]', filters), o = order && $('button[aria-pressed="true"]', order);
      ['agency', 'penalty', 'order'].forEach(function (k) { q['delete'](k); });
      if (f && f.getAttribute('data-f') === 'a') q.set('agency', f.getAttribute('data-v'));
      if (f && f.getAttribute('data-f') === 'p') q.set('penalty', '1');
      if (o && o.getAttribute('data-o') === 'v') q.set('order', 'amount');
      var s = q.toString();
      history.replaceState(history.state, '', location.pathname + (s ? '?' + s : '') + location.hash);
    }
    function draw() {
      var shown = 0, match = 0;
      rows.forEach(function (tr) {
        var ok = test(tr);
        if (ok) match++;
        tr.hidden = !(ok && shown < limit);
        if (!tr.hidden) shown++;
      });
      if (more) {
        more.hidden = shown >= match;
        var b = $('[data-step]', more);
        if (b) b.textContent = 'Show ' + Math.min(STEP, match - shown) + ' more';
      }
      if (count) { count.hidden = false; count.textContent = 'Showing ' + num(shown) + ' of ' + num(match) + (match === 1 ? ' record.' : ' records.'); }
    }
    if (filters) {
      filters.hidden = false;
      $$('button', filters).forEach(function (b) {
        b.addEventListener('click', function () {
          $$('button', filters).forEach(function (x) { x.setAttribute('aria-pressed', x === b ? 'true' : 'false'); });
          var f = b.getAttribute('data-f'), v = b.getAttribute('data-v');
          test = f === 'p' ? function (tr) { return tr.getAttribute('data-p') === '1'; }
            : f === 'a' ? function (tr) { return tr.getAttribute('data-a') === v; }
            : function () { return true; };
          limit = STEP; draw(); save();
        });
      });
      var want = params.get('agency') ? $$('button[data-f="a"]', filters).filter(function (b) { return b.getAttribute('data-v') === params.get('agency'); })[0]
        : params.get('penalty') ? $('button[data-f="p"]', filters) : null;
      if (want) want.click();
    }
    if (order) {
      order.hidden = false;
      $$('button', order).forEach(function (b) {
        b.addEventListener('click', function () {
          $$('button', order).forEach(function (x) { x.setAttribute('aria-pressed', x === b ? 'true' : 'false'); });
          var byAmount = b.getAttribute('data-o') === 'v';
          rows.sort(function (x, y) {
            return (byAmount ? y.getAttribute('data-v') - x.getAttribute('data-v') : 0) || x.getAttribute('data-i') - y.getAttribute('data-i');
          }).forEach(function (tr) { body.appendChild(tr); });
          limit = STEP; draw(); save();
        });
      });
      if (params.get('order') === 'amount') $('button[data-o="v"]', order).click();
    }
    if (more) {
      $('[data-step]', more).addEventListener('click', function () { limit += STEP; draw(); });
      $('[data-all]', more).addEventListener('click', function () { limit = Infinity; draw(); });
    }
    draw();
  }
  $$('table.recs').forEach(function (t) { if (t.id === 'recs') setupRecords(t); });

  /* ---- directory: A to Z filter ---- */
  var az = $('[data-az]'), dir = $('table.dir'), note = $('[data-filter-note]');
  if (az && dir && note) {
    var applyLetter = function () {
      var l = location.hash.replace('#', '');
      if (!/^([a-z]|0|all)$/.test(l)) l = 'all';
      var n = 0;
      $$('tbody tr', dir).forEach(function (tr) { tr.hidden = l !== 'all' && tr.getAttribute('data-l') !== l; if (!tr.hidden) n++; });
      $$('a', az).forEach(function (a) { if (a.getAttribute('data-l') === l) a.setAttribute('aria-current', 'true'); else a.removeAttribute('aria-current'); });
      note.hidden = l === 'all';
      note.textContent = n + (n === 1 ? ' listed company starts' : ' listed companies start') + ' with ' + (l === '0' ? 'a number' : l.toUpperCase()) + '. Ranks are from the full list.';
    };
    window.addEventListener('hashchange', applyLetter);
    applyLetter();
  }

  /* ---- directory: sorting ---- */
  var sorts = $('[data-sorts]');
  if (sorts && dir) {
    sorts.hidden = false;
    var body = $('tbody', dir);
    $$('button', sorts).forEach(function (b) {
      b.addEventListener('click', function () {
        $$('button', sorts).forEach(function (x) { x.setAttribute('aria-pressed', x === b ? 'true' : 'false'); });
        var m = b.getAttribute('data-s');
        $$('tr', body).sort(function (x, y) {
          if (m === 'k') return x.getAttribute('data-k') < y.getAttribute('data-k') ? -1 : 1;
          if (m === 'p') return y.getAttribute('data-p') - x.getAttribute('data-p') || x.getAttribute('data-i') - y.getAttribute('data-i');
          return x.getAttribute('data-i') - y.getAttribute('data-i');
        }).forEach(function (tr) { body.appendChild(tr); });
      });
    });
  }

  /* ---- states: find a state, and a short list that expands ---- */
  var stTable = $('[data-st-table]');
  if (stTable) {
    var stBox = $('[data-st-search]'), stIn = $('input', stBox), stMore = $('[data-st-more]'), stBtn = $('button', stMore),
      stNote = $('[data-st-note]'), stRows = $$('tbody tr', stTable), SHORT = 10, open = false;
    var drawStates = function () {
      var q = stIn.value.trim().toLowerCase(), hits = {}, n = 0;
      stRows.forEach(function (tr, i) {
        var k = tr.getAttribute('data-k'), ok = !q || k.indexOf(q) !== -1;
        if (ok && q) hits[k.split(' ').pop()] = 1;
        tr.hidden = q ? !ok : (!open && i >= SHORT);
        if (ok) n++;
      });
      $$('.usmap [data-st]').forEach(function (g) {
        if (q && !hits[g.getAttribute('data-st')]) g.setAttribute('class', 'dim'); else g.removeAttribute('class');
      });
      stMore.hidden = !!q || stRows.length <= SHORT;
      stBtn.textContent = open ? 'Show the top ' + SHORT + ' only' : 'Show all ' + stRows.length + ' states';
      stBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
      stNote.hidden = !q;
      stNote.textContent = n ? n + (n === 1 ? ' state matches.' : ' states match.') : 'No state with records matches that.';
    };
    stBox.hidden = false;
    stIn.addEventListener('input', drawStates);
    stIn.addEventListener('keydown', function (ev) {
      if (ev.key !== 'Enter') return;
      var first = stRows.filter(function (tr) { return !tr.hidden; })[0];
      if (first && stIn.value.trim()) location.href = $('a', first).getAttribute('href');
    });
    stBtn.addEventListener('click', function () { open = !open; drawStates(); });
    drawStates();
  }

  /* ---- agencies: tabs, and a list per agency that can be searched and sorted ---- */
  var agTabs = $('[data-ag-tabs]');
  if (agTabs) {
    var agLinks = $$('a[data-ag]', agTabs), agPanels = $$('[data-ag-panel]');
    var showAgency = function () {
      var id = location.hash.replace('#', '');
      if (!agPanels.some(function (p) { return p.id === id; })) id = agPanels[0] ? agPanels[0].id : '';
      agPanels.forEach(function (p) { p.hidden = p.id !== id; });
      agLinks.forEach(function (a) { if (a.getAttribute('data-ag') === id) a.setAttribute('aria-current', 'true'); else a.removeAttribute('aria-current'); });
    };
    agLinks.forEach(function (a) {
      a.addEventListener('click', function (ev) { ev.preventDefault(); history.replaceState(null, '', '#' + a.getAttribute('data-ag')); showAgency(); });
    });
    window.addEventListener('hashchange', showAgency);
    showAgency();
    agPanels.forEach(function (panel) {
      var tools = $('[data-ag-tools]', panel), input = $('input', tools), body = $('tbody', panel), rows = $$('tr', body),
        more = $('[data-ag-more]', panel), btn = $('button', more), count = $('[data-ag-count]', panel), limit = 10, mode = 'n';
      var draw = function () {
        var q = input.value.trim().toLowerCase(), shown = 0, match = 0;
        rows.forEach(function (tr) {
          var ok = !q || tr.getAttribute('data-k').indexOf(q) !== -1 || $('a', tr).textContent.toLowerCase().indexOf(q) !== -1;
          if (ok) match++;
          tr.hidden = !(ok && shown < limit);
          if (!tr.hidden) shown++;
        });
        more.hidden = false;
        btn.hidden = shown >= match;
        btn.textContent = 'Show ' + Math.min(25, match - shown) + ' more';
        count.textContent = match ? 'Showing ' + num(shown) + ' of ' + num(match) + '.' : 'No listed company matches that.';
      };
      $$('button', tools).forEach(function (b) {
        b.addEventListener('click', function () {
          $$('button', tools).forEach(function (x) { x.setAttribute('aria-pressed', x === b ? 'true' : 'false'); });
          mode = b.getAttribute('data-s');
          rows.sort(function (x, y) {
            if (mode === 'k') return x.getAttribute('data-k') < y.getAttribute('data-k') ? -1 : 1;
            if (mode === 'p') return y.getAttribute('data-p') - x.getAttribute('data-p') || x.getAttribute('data-i') - y.getAttribute('data-i');
            return x.getAttribute('data-i') - y.getAttribute('data-i');
          }).forEach(function (tr) { body.appendChild(tr); });
          draw();
        });
      });
      input.addEventListener('input', function () { limit = 10; draw(); });
      btn.addEventListener('click', function () { limit += 25; draw(); });
      tools.hidden = false;
      draw();
    });
  }

  /* ---- compare ---- */
  function loadCompany(slug) {
    return fetch('/api/v1/company/' + slug + '.json').then(function (r) {
      if (r.ok && /json/.test(r.headers.get('Content-Type') || '')) return r.json();
      return crypto.subtle.digest('SHA-256', new TextEncoder().encode(slug)).then(function (d) {
        return getJSON('/api/v1/tail/' + ('0' + new Uint8Array(d)[0].toString(16)).slice(-2) + '.json');
      }).then(function (j) { return Object.prototype.hasOwnProperty.call(j, slug) ? j[slug] : null; });
    }).catch(function () { return null; });
  }
  function svgEl(tag, attrs, parent) {
    var n = document.createElementNS('http://www.w3.org/2000/svg', tag);
    Object.keys(attrs).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    if (parent) parent.appendChild(n);
    return n;
  }
  // The records number of a family, member or bucket: records_confirmed (no summary rows, a matter filed
  // under several case numbers once); record_count / records only in data written before it existed.
  function recs(o) { o = o || {}; return o.records_confirmed != null ? o.records_confirmed : o.record_count != null ? o.record_count : o.records || 0; }
  function summ(o) { var n = (o || {}).summaries || 0; return n ? ' + ' + num(n) + (n === 1 ? ' summary' : ' summaries') : ''; }
  function decadeChart(byDecade, decades, parent) {
    var W = 300, H = 120, pad = 18, gap = 6, bw = (W - (decades.length - 1) * gap) / decades.length, top = 1;
    decades.forEach(function (d) { top = Math.max(top, recs(byDecade[d])); });
    var svg = svgEl('svg', { 'class': 'chart', viewBox: '0 0 ' + W + ' ' + H, role: 'img', 'aria-label': 'Confirmed records by decade' }, parent);
    svgEl('line', { 'class': 'c-axis', x1: 0, x2: W, y1: H - pad, y2: H - pad }, svg);
    decades.forEach(function (d, i) {
      var v = recs(byDecade[d]), h = v ? Math.max(2, (H - pad - 18) * v / top) : 0, x = i * (bw + gap);
      if (v) svgEl('rect', { 'class': 'c-bar' + (v === top ? ' hi' : ''), x: x, y: H - pad - h, width: bw, height: h }, svg);
      if (v) svgEl('text', { 'class': 'c-val', x: x + bw / 2, y: H - pad - h - 4, 'text-anchor': 'middle' }, svg).textContent = num(v);
      svgEl('text', { 'class': 'c-lab', x: x + bw / 2, y: H - 4, 'text-anchor': 'middle' }, svg).textContent = "'" + d.slice(2, 4);
    });
  }
  var pick = $('[data-pick]');
  if (pick && cmpHost) {
    var pickSel = $('select', pick), pickBtn = $('button', pick), have = picked();
    $$('option', pickSel).forEach(function (o) { if (have.indexOf(o.value) !== -1) o.disabled = true; });
    pick.hidden = false;
    if (have.length >= 3) { pickSel.disabled = true; pickBtn.disabled = true; pickBtn.textContent = 'Three picked. Remove one to add another'; }
    pickBtn.addEventListener('click', function () {
      if (pickSel.value) location.href = compareUrl(have.concat([pickSel.value]));
      else pickSel.focus();
    });
  }
  if (cmpHost) {
    var slugs = picked();
    if (slugs.length) Promise.all(slugs.map(loadCompany)).then(function (cs) {
      cmpHost.textContent = '';
      cmpHost.className = 'cmp n' + slugs.length;
      var decades = {};
      cs.forEach(function (c) { if (c) Object.keys(c.totals.by_decade).forEach(function (d) { if (/^(19[6-9]|20)\d0s$/.test(d)) decades[d] = 1; }); });
      decades = Object.keys(decades).sort();
      cs.forEach(function (c, i) {
        var col = el('article', null, cmpHost, 'cmp-col'), rest = slugs.filter(function (x, j) { return j !== i; });
        if (!c) { el('p', 'That company could not be loaded.', col, 'lead'); el('a', 'Remove', el('p', null, col, 'small')).href = compareUrl(rest); return; }
        var h = el('h2', null, col, 'mid'), a = el('a', c.label || c.display_name, h);
        a.href = c.tier === 'page' ? '/c/' + c.slug + '/' : '/t/?s=' + c.slug;
        var where = [c.top_entity.hq_city, c.top_entity.hq_state].filter(Boolean).join(', ');
        var meta = el('p', where || 'Headquarters not on file', col, 'small muted');
        meta.appendChild(document.createTextNode(' · ')); el('a', 'Remove', meta).href = compareUrl(rest);
        [[num(recs(c.totals)), 'Confirmed records' + summ(c.totals)], [money(c.totals.penalty_total_usd) || '$0', 'Penalties on record'],
         [c.family_size ? num(c.family_size) : 'n/a', 'Legal entities in the family'], [num(c.totals.possible_match_count), 'Possible matches, not counted']].forEach(function (n) {
          el('p', n[0], col, 'numeral sm'); el('p', n[1], col, 'small cmp-cap');
        });
        if (decades.length) { el('h3', 'Records by decade', col, 'tile-h cmp-h'); decadeChart(c.totals.by_decade, decades, col); }
        el('h3', 'Records by agency', col, 'tile-h cmp-h');
        var ul = el('ul', null, col, 'bd'), ag = Object.keys(c.totals.by_agency).filter(function (k) { return recs(c.totals.by_agency[k]) || c.totals.by_agency[k].summaries || k.indexOf('Multiple agencies') === 0; }).sort(function (x, y) { return recs(c.totals.by_agency[y]) - recs(c.totals.by_agency[x]); });
        ag.slice(0, 5).forEach(function (k) { var li = el('li', null, ul); el('span', k.indexOf('Multiple agencies') === 0 ? 'Employer summaries (several agencies)' : k, li, 'bd-name'); el('span', num(recs(c.totals.by_agency[k])) + summ(c.totals.by_agency[k]), li, 'v'); });
        if (!ag.length) el('li', 'None', ul);
        var dated = c.records.filter(function (r) { return r.event_date; }), big = c.records.filter(function (r) { return r.penalty_usd && !r.summary_label && !r.same_matter_as; }).sort(function (x, y) { return y.penalty_usd - x.penalty_usd; })[0];
        el('h3', 'Dates and largest penalty', col, 'tile-h cmp-h');
        ul = el('ul', null, col, 'bd');
        [['Latest record', dated.length ? dated[0].event_date : 'none'], ['Earliest record', dated.length ? dated[dated.length - 1].event_date : 'none'],
         ['Largest single penalty', big ? money(big.penalty_usd) : 'none']].forEach(function (p) { var li = el('li', null, ul); el('span', p[0], li, 'bd-name'); el('span', p[1], li, 'v strong'); });
      });
      if (slugs.length < 3) el('p', 'Search above to add ' + (slugs.length === 1 ? 'a second company.' : 'a third company.'), el('article', null, cmpHost, 'cmp-col cmp-add'), 'lead muted');
    });
  }

  /* ---- small-company page (/t/?s=slug) ---- */
  var host = $('[data-tail]');
  if (host) {
    var slug = new URLSearchParams(location.search).get('s') || '';
    var say = function (text) {
      host.textContent = '';
      var s = el('section', null, host, 'wrap page-head');
      el('p', text, s, 'lead');
      var p = el('p', null, s, 'small'); el('a', 'Browse the company list', p).href = '/companies/';
    };
    var table = function (rows, top, id, parent) {
      var wrap = el('div', null, parent, 'scroll'), t = el('table', null, wrap, 'recs'), h = el('tr', null, el('thead', null, t)), b = el('tbody', null, t);
      t.id = id;
      ['Date', 'Record', 'Amount', 'Name in the record', 'Attached to, and why'].forEach(function (c) { el('th', c, h, c === 'Amount' ? 'r' : '').scope = 'col'; });
      var members = {};
      (top.members || []).forEach(function (m) { members[m.entity_id] = m; });
      rows.forEach(function (r) {
        var tr = el('tr', null, b), td;
        function cell(label, text, cls) { var c = el('td', text, tr, cls || ''); c.setAttribute('data-h', label); return c; }
        tr.setAttribute('data-v', r.penalty_usd || 0);
        cell('Date', r.event_date || (r.summary_label ? 'summary, undated' : 'undated'), 'nw c-date');
        td = cell('Record', null, 'c-rec');
        el('span', r.agency || 'Agency not given', td, 'small kind'); el('br', null, td);
        if (/^https?:\/\//.test(r.official_url)) { var a = el('a', r.title || r.record_id, td); a.href = r.official_url; a.rel = 'noopener'; }
        else td.textContent = r.title || r.record_id;
        if (r.location) { el('br', null, td); el('span', r.location, td, 'small muted'); }
        if (r.summary_label) {
          el('br', null, td); el('strong', r.summary_label, td, 'flag');
          if (r.summary_parts && r.summary_parts.length) {
            var sp = el('div', null, td, 'sp'); if (r.summary) sp.title = r.summary;
            r.summary_parts.forEach(function (p) {
              var box = el('div', null, sp, 'sp-a'), dl; el('p', p.agency, box, 'sp-h'); dl = el('dl', null, box);
              p.items.forEach(function (it) {
                var row = el('div', null, dl);
                el('dt', it.label, row);
                el('dd', typeof it.value === 'string' ? it.value : it.money ? money(it.value) : num(it.value), row);
              });
            });
          } else if (r.summary) { el('br', null, td); el('span', r.summary, td, 'small'); }
        }
        if (r.status) { el('br', null, td); el('span', 'Status: ' + r.status, td, 'small muted'); }
        if (r.same_matter_records && r.same_matter_records.length) {
          el('br', null, td); el('strong', 'Filed under more than one case number; counted once', td, 'flag'); el('br', null, td);
          var also = el('span', 'Also filed as: ', td, 'small muted');
          r.same_matter_records.forEach(function (o, i) { if (i) also.appendChild(document.createTextNode(' · ')); var l = el('a', o.title || o.record_id, also); if (/^https?:\/\//.test(o.official_url)) l.href = o.official_url; l.rel = 'noopener'; });
        }
        cell('Amount', money(r.penalty_usd), 'r c-amt');
        cell('Named as', r.party_name, 'c-name' + (key(r.party_name || '') === key(r.matched_entity || '') ? ' same' : ''));
        td = cell('Attached to', null, 'c-att');
        var m = members[r.matched_entity_id], chain = (m && m.chain_to_top) || [];
        el('span', niceName(r.matched_entity || ''), td); el('br', null, td);
        var rel = !m ? 'in this family' : m.is_top ? 'this company' : chain.length === 1 ? 'subsidiary' : chain.length ? 'subsidiary of ' + niceName(chain[0].parent_name) : 'in this family';
        if ((r.evidence || '').indexOf("former name '") >= 0) rel += ', under a former name';
        el('span', rel, td, 'small rel'); el('br', null, td);
        if (r.match_why) { el('span', r.match_why, td, 'small muted'); td.appendChild(document.createTextNode(' ')); }
        el('span', r.grade, td, 'pill g-' + String(r.grade).toLowerCase());
        if (r.predates_recorded_ownership) { el('br', null, td); el('strong', 'before recorded ownership by ' + top.display_name, td, 'flag'); }
      });
    };
    var block = function (title, noteText) {
      var s = el('section', null, host, 'wrap rule sec tight'), g = el('div', null, s, 'grid stack'), left = el('div', null, g, 'span3');
      el('h2', title, left, 'mid');
      if (noteText) el('p', noteText, left, 'small muted side-note');
      return el('div', null, g, 'span9');
    };
    var show = function (c) {
      c = Object.assign({}, c, { display_name: c.label || c.display_name });
      document.title = c.display_name + ' - ' + document.title.split(' - ').pop();
      host.textContent = '';
      var head = el('section', null, host, 'wrap page-head'), crumbs = el('nav', null, head, 'crumbs small');
      crumbs.setAttribute('aria-label', 'Breadcrumb');
      el('a', 'Companies', crumbs).href = '/companies/';
      crumbs.appendChild(document.createTextNode(' / ' + c.display_name));
      el('p', 'Company family and its public records', head, 'small muted eyebrow');
      el('h1', c.display_name, head, 'giant ' + (c.display_name.length <= 34 ? 'title-lg' : c.display_name.length <= 60 ? 'title-md' : 'title-sm'));
      var chips = el('ul', null, head, 'chips static tail-chips'), ids = c.top_entity.identifiers || {};
      
      [['ticker', 'Ticker'], ['cik', 'SEC CIK'], ['lei', 'LEI']].forEach(function (p) { if (ids[p[0]] && ids[p[0]].length) el('li', p[1] + ' ' + ids[p[0]].slice(0, 2).join(', '), chips); });
      var where = [c.top_entity.hq_city, c.top_entity.hq_state].filter(Boolean).join(', ');
      if (where) el('li', where, chips);
      var nums = el('section', null, host, 'wrap rule nums'), g = el('div', null, nums, 'grid stack');
      [[num(recs(c.totals)), 'Confirmed records', 'match grades A and B' + summ(c.totals)],
       [money(c.totals.penalty_total_usd) || '$0', 'Penalties on record', 'as stated in the source records'],
       [num(c.totals.possible_match_count), 'Possible matches', 'not confirmed, never counted']].forEach(function (n) {
        var d = el('div', null, g, 'span4'); el('p', n[0], d, 'numeral');
        var cap = el('p', n[1], d, 'small cap'); el('br', null, cap); cap.appendChild(document.createTextNode(n[2]));
      });
      var body = block('Records', "Newest first. Each title links to the official record. Status is the source's own word.");
      var shown = c.records.filter(function (r) { return !r.same_matter_as; });   // one row per matter
      if (shown.length) table(shown, c, 'recs', body); else el('p', 'No confirmed records.', body, 'lead');
      if (c.records_not_shown) el('p', num(c.records_not_shown) + ' more records are not listed.', body, 'small muted');
      body = block('Possible matches (not confirmed)');
      el('p', 'These records name a party with the same name as a company in this family but could not be confirmed. They may concern a different business and are not counted above.', body, 'lead poss-lead');
      if (c.possible_matches.length) table(c.possible_matches, c, 'poss', body); else el('p', 'None.', body, 'small muted');
      if (c.possible_matches_not_shown) el('p', num(c.possible_matches_not_shown) + ' more possible matches are not listed.', body, 'small muted');
      if (c.sources && c.sources.length) {
        body = block('Sources');
        var ul = el('ul', null, body, 'plain small');
        c.sources.forEach(function (x) { el('li', x.name + ' (' + x.publisher + '). Licence: ' + x.licence, ul); });
      }
    };
    if (!/^[a-z0-9][a-z0-9_-]*$/.test(slug)) say('No company was given.');
    else crypto.subtle.digest('SHA-256', new TextEncoder().encode(slug)).then(function (d) {
      return getJSON('/api/v1/tail/' + ('0' + new Uint8Array(d)[0].toString(16)).slice(-2) + '.json');
    }).then(function (j) {
      if (Object.prototype.hasOwnProperty.call(j, slug)) show(j[slug]); else say('That company was not found.');
    }).catch(function () { say('This company record could not be loaded.'); });
  }
})();
