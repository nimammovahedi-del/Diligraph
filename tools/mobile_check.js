// Phone layout check for the static site. Needs Playwright (not a dependency of this repo).
//
//   python3 -m http.server 8766 --directory build/site &     # any static server over an export
//   node tools/mobile_check.js http://127.0.0.1:8766 [--shots DIR]
//
// Loads every page type at 360x740 and 390x844 CSS px (mobile, touch), plus the landing and a company
// page in landscape (844x390), and fails when:
//   - the page is wider than the phone: the layout viewport grows past the device width (a phone then
//     zooms the whole page out), or any element or text runs past the right edge outside a sideways
//     scrolling box (long names, unbroken tokens, big amounts);
//   - a navigation or primary control is under 44x44 CSS px;
//   - visible text is under 13px, or its contrast with the background under it is below 4.5:1
//     (3:1 for text of 24px and more);
//   - the header is taller than 64px, or the menu button does not open the menu;
//   - on the landing page at 360x740 the search box is not fully on the first screen;
//   - on a company page the section bar does not stay at the top while scrolling, or a record
//     filter is not kept in the address after a reload.
// Company, state and small-company paths are found from the export itself (/api/v1/companies.json
// and the tail bundles).
'use strict';
const { chromium } = require('playwright');

const base = (process.argv[2] || 'http://127.0.0.1:8766').replace(/\/$/, '');
const shotsAt = process.argv.indexOf('--shots');
const shots = shotsAt > 0 ? process.argv[shotsAt + 1] : null;
const MIN_TAP = 44;
const MIN_TEXT = 13;
const MAX_HEADER = 64;
// Controls a thumb has to hit: navigation, search, menu, tabs, filters, paging, letters, pickers, row links.
const CONTROLS = [
  '.top a', '.top button', '.search input', '.search button', '.az a', '.chips button', '.ag-tabs a',
  '.more button', '.pick select', '.pick button', '.box', '.faq summary', 'details.poss summary',
  'details.kinds summary', '.jump a', '.to-top', '.fold-more button', '.results a', '.dir td a', '.actions a',
  '.ag-more button', '[data-st-more] button',
].join(',');

async function pages(browser) {
  const p = await browser.newPage();
  const list = await (await p.request.get(base + '/api/v1/companies.json')).json();
  const big = list[0].slug;
  let tail = null;
  for (let i = 0; i < 256 && !tail; i++) {
    const r = await p.request.get(base + '/api/v1/tail/' + i.toString(16).padStart(2, '0') + '.json');
    if (r.ok()) { const keys = Object.keys(await r.json()); if (keys.length) tail = keys[0]; }
  }
  await p.close();
  const out = [
    ['landing', '/'], ['companies', '/companies/'], ['company', '/c/' + big + '/'],
    ['states', '/states/'], ['state', '/states/tx/'], ['agencies', '/agencies/'],
    ['summaries', '/agencies/employer-summaries/'], ['compare', '/compare/?c=' + list.slice(0, 2).map((c) => c.slug).join(',')],
    ['method', '/method/'], ['docs', '/docs/'], ['404', '/404.html'],
  ];
  if (tail) out.push(['small-company', '/t/?s=' + tail]);
  return out;
}

async function audit(page, deviceWidth) {
  return page.evaluate(({ CONTROLS, MIN_TAP, MIN_TEXT, MAX_HEADER, deviceWidth }) => {
    const problems = [];
    const vw = deviceWidth;
    const inScroller = (el) => {
      for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
        const o = getComputedStyle(a).overflowX;
        if (o === 'auto' || o === 'scroll' || o === 'hidden' || o === 'clip') return true;
      }
      return false;
    };
    const visible = (el) => {
      const r = el.getBoundingClientRect(), s = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && !el.closest('[hidden]');
    };
    // A page wider than the phone widens the layout viewport (innerWidth), so compare with the device.
    if (window.innerWidth > vw || document.documentElement.scrollWidth > vw)
      problems.push(`page wider than the phone: layout ${window.innerWidth}px, content ${document.documentElement.scrollWidth}px, device ${vw}px`);
    const wide = [];
    for (const el of document.querySelectorAll('body *')) {
      const r = el.getBoundingClientRect();
      if (r.width && r.right > vw + 0.5 && getComputedStyle(el).position !== 'fixed' && !inScroller(el))
        wide.push(`${el.tagName.toLowerCase()}.${el.getAttribute('class') || ''} ends at ${Math.round(r.right)}`);
    }
    const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (tw.nextNode()) {
      const t = tw.currentNode, el = t.parentElement;
      if (!t.textContent.trim() || !el || inScroller(el)) continue;
      const range = document.createRange(); range.selectNodeContents(t);
      const r = range.getBoundingClientRect();
      if (r.width && r.right > vw + 0.5) wide.push(`text "${t.textContent.trim().slice(0, 30)}" ends at ${Math.round(r.right)}`);
    }
    if (wide.length) problems.push('past the right edge: ' + wide.slice(0, 4).join('; '));

    for (const el of document.querySelectorAll(CONTROLS)) {
      if (!visible(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.height < MIN_TAP - 0.5 || r.width < MIN_TAP - 0.5)
        problems.push(`small target ${Math.round(r.width)}x${Math.round(r.height)}: ${el.tagName.toLowerCase()} "${(el.textContent || el.getAttribute('aria-label') || el.placeholder || '').trim().slice(0, 30)}"`);
    }
    const head = document.querySelector('.top');
    if (head && head.getBoundingClientRect().height > MAX_HEADER + 0.5) problems.push(`header ${Math.round(head.getBoundingClientRect().height)}px tall`);

    // contrast: text colour against the first solid background behind it
    const rgb = (s) => (s.match(/[\d.]+/g) || []).map(Number);
    const lum = ([r, g, b]) => [r, g, b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; })
      .reduce((a, v, i) => a + v * [0.2126, 0.7152, 0.0722][i], 0);
    const bgOf = (el) => {
      for (let a = el; a; a = a.parentElement) {
        const s = getComputedStyle(a);
        if (s.backgroundImage !== 'none') return null;
        const c = rgb(s.backgroundColor);
        if (c.length >= 3 && (c.length === 3 || c[3] > 0.95)) return c.slice(0, 3);
      }
      return [255, 255, 255];
    };
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const seen = new Set();
    while (walker.nextNode()) {
      const el = walker.currentNode.parentElement;
      if (!el || seen.has(el) || !walker.currentNode.textContent.trim() || el.closest('svg, .vh, [aria-hidden="true"]')) continue;
      seen.add(el);
      if (!visible(el)) continue;
      const s = getComputedStyle(el), fs = parseFloat(s.fontSize);
      if (fs < MIN_TEXT - 0.01) problems.push(`text ${fs}px: ${el.tagName.toLowerCase()}.${el.className} "${el.textContent.trim().slice(0, 30)}"`);
      const fg = rgb(s.color), bg = bgOf(el);
      if (!bg || (fg.length > 3 && fg[3] < 1) || el.closest(':disabled')) continue;
      const [hi, lo] = [lum(fg.slice(0, 3)), lum(bg)].sort((a, b) => b - a), ratio = (hi + 0.05) / (lo + 0.05);
      const need = fs >= 24 || (fs >= 18.66 && parseInt(s.fontWeight, 10) >= 700) ? 3 : 4.5;
      if (ratio < need - 0.005) problems.push(`contrast ${ratio.toFixed(2)}:1 (needs ${need}): ${el.tagName.toLowerCase()}.${el.className} "${el.textContent.trim().slice(0, 30)}"`);
    }
    const input = document.querySelector('input[type="search"]');
    if (input && visible(input) && parseFloat(getComputedStyle(input).fontSize) < 16) problems.push('search input under 16px (iOS zooms)');
    return [...new Set(problems)];
  }, { CONTROLS, MIN_TAP, MIN_TEXT, MAX_HEADER, deviceWidth });
}

async function companyChecks(page, url) {
  const problems = [];
  const jump = page.locator('[data-jump]');
  if (!(await jump.count())) return ['no section bar on the company page'];
  await page.evaluate(() => { const h = document.getElementById('h-recs'); window.scrollTo({ top: h.getBoundingClientRect().top + window.scrollY, behavior: 'instant' }); });
  await page.waitForTimeout(100);
  const top = await jump.evaluate((n) => n.getBoundingClientRect().top);
  if (Math.abs(top) > 1) problems.push(`section bar not stuck to the top while scrolling (top ${Math.round(top)})`);
  const chip = page.locator('[data-filters="recs"] button[data-f="a"]').first();
  if (await chip.count()) {
    const v = await chip.getAttribute('data-v');
    await chip.tap();
    if (!new URL(page.url()).searchParams.get('agency')) problems.push('agency filter not kept in the address');
    await page.reload({ waitUntil: 'networkidle' });
    const pressed = await page.locator(`[data-filters="recs"] button[data-v="${v}"]`).getAttribute('aria-pressed');
    if (pressed !== 'true') problems.push('agency filter lost after a reload');
    await page.goto(url, { waitUntil: 'networkidle' });
  }
  return problems;
}

(async () => {
  const browser = await chromium.launch();
  const list = await pages(browser);
  let failed = 0;
  const runs = [];
  for (const [w, h] of [[360, 740], [390, 844]]) for (const pg of list) runs.push([w, h, pg]);
  for (const pg of list.filter(([n]) => n === 'landing' || n === 'company' || n === 'companies')) runs.push([844, 390, pg]);
  for (const [w, h, [name, path]] of runs) {
    const ctx = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
    const page = await ctx.newPage();
    await page.goto(base + path, { waitUntil: 'networkidle' });
    const problems = await audit(page, w);
    if (name === 'landing' && w === 360) {
      const b = await page.locator('.blueblock .search').boundingBox();
      if (!b || b.y + b.height > h) problems.push(`search box not on the first screen at ${w}x${h} (bottom at ${b ? Math.round(b.y + b.height) : '?'})`);
    }
    const btn = page.locator('[data-menu-button]');
    if (await btn.count()) {
      if ((await btn.getAttribute('aria-expanded')) !== 'false') problems.push('menu button not collapsed at load');
      const before = await page.locator('.top').evaluate((n) => n.getBoundingClientRect().height);
      await btn.tap();
      if ((await btn.getAttribute('aria-expanded')) !== 'true') problems.push('menu button does not open the menu');
      const hiddenLinks = await page.locator('#site-menu a').evaluateAll((as) => as.filter((a) => !a.getBoundingClientRect().height).length);
      if (hiddenLinks) problems.push(`${hiddenLinks} menu links not shown when open`);
      const btnTop = await btn.evaluate((n) => n.getBoundingClientRect().top);
      if (shots && w === 390 && name === 'landing') await page.screenshot({ path: `${shots}/m-menu-open.png` });
      await btn.tap();
      const after = await page.locator('.top').evaluate((n) => n.getBoundingClientRect().height);
      if (Math.abs(before - after) > 0.5) problems.push('header height changes after the menu is used');
      if (btnTop < 0) problems.push('menu button moves off screen when opened');
    } else if (w < 980) problems.push('no menu button');
    if (name === 'company' && w < 600) problems.push(...await companyChecks(page, base + path));
    if (shots && w === 390) await page.screenshot({ path: `${shots}/m-${name}.png`, fullPage: true });
    console.log(`${problems.length ? 'FAIL' : 'ok  '} ${w}x${h} ${name}${problems.length ? '\n  - ' + problems.join('\n  - ') : ''}`);
    failed += problems.length ? 1 : 0;
    await ctx.close();
  }
  await browser.close();
  console.log(failed ? `${failed} page checks failed` : 'all page checks passed');
  process.exit(failed ? 1 : 0);
})();
