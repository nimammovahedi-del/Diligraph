window.occApp = window.occApp || {};

occApp.baseHref = 'https://occ.gov';
// occApp.baseHref = 'https://www2.occ.gov';

(function (d, s) {
  s = d.createElement('script');
  s.src = occApp.baseHref + '/scripts/apps-ext-loader.js';
  d.head.appendChild(s);
})(document);