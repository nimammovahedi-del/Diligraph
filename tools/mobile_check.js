// Phone layout check for the static site. Needs Playwright (not a dependency of this repo).
//
//   python3 -m http.server 8766 --directory build/site &     # any static server over an export
//   node tools/mobile_check.js http://127.0.0.1:8766 [--shots DIR]
//
// Loads every page type at 360 and 390 CSS px wide (mobile, touch) and fails when the page scrolls
// sideways, when a navigation or primary control is smaller than 40x40 CSS px, when visible text is
// under 13px, or when the menu button does not open the menu. Company, state and small-company paths
// are found from the export itself (/api/v1/companies.json and the tail bundles).
'use strict';
const { chromium } = require('playwright');

const base = (process.argv[2] || 'http://127.0.0.1:8766').replace(/\/$/, '');
const shotsAt = process.argv.indexOf('--shots');
const shots = shotsAt > 0 ? process.argv[shotsAt + 1] : null;
const MIN_TAP = 40;
const MIN_TEXT = 13;
// Controls a thumb has to hit: navigation, search, menu, tabs, filters, paging, letters, pickers.
const CONTROLS = [
  '.top a', '.top button', '.search input', '.search button', '.az a', '.chips button', '.ag-tabs a',
  '.more button', '.pick select', '.pick button', '.box', '.faq summary', 'details.poss summary',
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

async function audit(page) {
  return page.evaluate(({ CONTROLS, MIN_TAP, MIN_TEXT }) => {
    const problems = [];
    const vw = window.innerWidth;
    if (document.documentElement.scrollWidth > vw) {
      const wide = [...document.querySelectorAll('body *')].filter((el) => {
        const r = el.getBoundingClientRect();
        return r.right > vw + 1 && !el.closest('.scroll, .ag-tabs, .nav-links, .az');
      }).slice(0, 3).map((el) => el.tagName.toLowerCase() + '.' + el.className);
      problems.push(`page scrolls sideways: ${document.documentElement.scrollWidth} > ${vw} (${wide.join(' ')})`);
    }
    const visible = (el) => {
      const r = el.getBoundingClientRect(), s = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && !el.closest('[hidden]');
    };
    for (const el of document.querySelectorAll(CONTROLS)) {
      if (!visible(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.height < MIN_TAP - 0.5 || r.width < MIN_TAP - 0.5)
        problems.push(`small target ${Math.round(r.width)}x${Math.round(r.height)}: ${el.tagName.toLowerCase()} "${(el.textContent || el.getAttribute('aria-label') || el.placeholder || '').trim().slice(0, 30)}"`);
    }
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const seen = new Set();
    while (walker.nextNode()) {
      const el = walker.currentNode.parentElement;
      if (!el || seen.has(el) || !walker.currentNode.textContent.trim() || el.closest('svg, .vh, [aria-hidden="true"]')) continue;
      seen.add(el);
      if (!visible(el)) continue;
      const fs = parseFloat(getComputedStyle(el).fontSize);
      if (fs < MIN_TEXT - 0.01) problems.push(`text ${fs}px: ${el.tagName.toLowerCase()}.${el.className} "${el.textContent.trim().slice(0, 30)}"`);
    }
    const input = document.querySelector('input[type="search"]');
    if (input && visible(input) && parseFloat(getComputedStyle(input).fontSize) < 16) problems.push('search input under 16px (iOS zooms)');
    return [...new Set(problems)];
  }, { CONTROLS, MIN_TAP, MIN_TEXT });
}

(async () => {
  const browser = await chromium.launch();
  const list = await pages(browser);
  let failed = 0;
  for (const [w, h] of [[360, 740], [390, 844]]) {
    for (const [name, path] of list) {
      const ctx = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
      const page = await ctx.newPage();
      await page.goto(base + path, { waitUntil: 'networkidle' });
      const problems = await audit(page);
      const btn = page.locator('[data-menu-button]');
      if (await btn.count()) {
        if ((await btn.getAttribute('aria-expanded')) !== 'false') problems.push('menu button not collapsed at load');
        await btn.tap();
        if ((await btn.getAttribute('aria-expanded')) !== 'true') problems.push('menu button does not open the menu');
        const hiddenLinks = await page.locator('#site-menu a').evaluateAll((as) => as.filter((a) => !a.getBoundingClientRect().height).length);
        if (hiddenLinks) problems.push(`${hiddenLinks} menu links not shown when open`);
        if (shots && w === 390 && name === 'landing') await page.screenshot({ path: `${shots}/m-menu-open.png` });
        await btn.tap();
      } else problems.push('no menu button');
      if (shots && w === 390) await page.screenshot({ path: `${shots}/m-${name}.png`, fullPage: true });
      console.log(`${problems.length ? 'FAIL' : 'ok  '} ${w} ${name}${problems.length ? '\n  - ' + problems.join('\n  - ') : ''}`);
      failed += problems.length ? 1 : 0;
      await ctx.close();
    }
  }
  await browser.close();
  console.log(failed ? `${failed} page checks failed` : 'all page checks passed');
  process.exit(failed ? 1 : 0);
})();
