/* MrJobs cookie consent banner.
   Google Analytics and AdSense load ONLY after Accept, never before a
   choice and never after Reject. The choice is kept in localStorage
   under 'mrjobs-cookie-consent' ('accepted' or 'rejected') and can be
   changed from the footer Cookie settings button. Reject also clears
   the _ga cookies. See /cookie-policy.html for details. */
(function () {
  var KEY = 'mrjobs-cookie-consent';
  var GA_ID = 'G-QPQCFWE9EP';
  var ADS_CLIENT = 'ca-pub-6876303205254884';
  var googleLoaded = false;
  var bar = null;

  function saved() {
    try { return window.localStorage ? localStorage.getItem(KEY) : null; }
    catch (e) { return null; }
  }
  function store(choice) {
    try { if (window.localStorage) localStorage.setItem(KEY, choice); }
    catch (e) { /* ignore, banner simply returns on the next page */ }
  }
  function clearGoogleCookies() {
    document.cookie.split(';').forEach(function (c) {
      var name = c.split('=')[0].trim();
      if (name.indexOf('_ga') === 0 || name.indexOf('_gid') === 0 ||
          name.indexOf('_gat') === 0 || name.indexOf('_gcl') === 0 ||
          name === '__gads' || name === '__gpi') {
        document.cookie = name + '=; Max-Age=0; path=/';
        document.cookie = name + '=; Max-Age=0; path=/; domain=.' + location.hostname;
      }
    });
  }
  function loadGoogle() {
    if (googleLoaded) return;
    googleLoaded = true;
    window.dataLayer = window.dataLayer || [];
    window.gtag = window.gtag || function () { window.dataLayer.push(arguments); };
    window.gtag('js', new Date());
    window.gtag('config', GA_ID);
    var ga = document.createElement('script');
    ga.async = true;
    ga.src = 'https://www.googletagmanager.com/gtag/js?id=' + GA_ID;
    document.head.appendChild(ga);
    function loadAds() {
      var ads = document.createElement('script');
      ads.async = true;
      ads.src = 'https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=' + ADS_CLIENT;
      ads.crossOrigin = 'anonymous';
      document.head.appendChild(ads);
    }
    if (document.readyState === 'complete') loadAds();
    else window.addEventListener('load', loadAds);
  }
  function hide() {
    if (bar && bar.parentNode) bar.parentNode.removeChild(bar);
    bar = null;
    document.body.style.paddingBottom = '';
  }
  function choose(choice) {
    store(choice);
    hide();
    if (choice === 'accepted') { loadGoogle(); return; }
    clearGoogleCookies();
    /* Scripts already loaded this visit cannot be unloaded, so reload
       once to make a change from Accept to Reject take full effect. */
    if (googleLoaded) location.reload();
  }
  function build() {
    if (document.getElementById('cookieConsent')) return;
    if (!document.getElementById('cookieConsentStyle')) {
      var style = document.createElement('style');
      style.id = 'cookieConsentStyle';
      style.textContent =
        '#cookieConsent{position:fixed;left:0;right:0;bottom:0;z-index:9999;background:#ffffff;' +
        'border-top:3px solid #2d849e;box-shadow:0 -2px 14px rgba(0,0,0,.18);padding:10px 14px;' +
        'font-family:inherit;color:#222}' +
        '#cookieConsent .cc-inner{max-width:1100px;margin:0 auto;display:flex;align-items:center;' +
        'gap:12px;flex-wrap:wrap}' +
        '#cookieConsent p{margin:0;flex:1 1 300px;font-size:13.5px;line-height:1.45}' +
        '#cookieConsent a{color:#2d849e;text-decoration:underline}' +
        '#cookieConsent .cc-btns{display:flex;gap:8px}' +
        '#cookieConsent button{min-width:104px;min-height:42px;border-radius:8px;padding:9px 18px;' +
        'font-size:14px;font-weight:700;cursor:pointer}' +
        '#cookieConsentAccept{background:#2d849e;color:#fff;border:2px solid #2d849e}' +
        '#cookieConsentReject{background:#fff;color:#2d849e;border:2px solid #2d849e}' +
        '@media (max-width:600px){#cookieConsent .cc-btns{width:100%}#cookieConsent button{flex:1}}';
      document.head.appendChild(style);
    }
    bar = document.createElement('div');
    bar.id = 'cookieConsent';
    bar.setAttribute('role', 'dialog');
    bar.setAttribute('aria-label', 'Cookie consent');
    bar.innerHTML =
      '<div class="cc-inner">' +
      '<p>We use cookies from Google Analytics and Google AdSense to count visits and ' +
      '(when ads run) to serve ads. They load only if you accept. ' +
      'See our <a href="/cookie-policy.html">Cookie Policy</a> and <a href="/privacy.html">Privacy</a>.</p>' +
      '<div class="cc-btns">' +
      '<button type="button" id="cookieConsentReject">Reject</button>' +
      '<button type="button" id="cookieConsentAccept">Accept</button>' +
      '</div></div>';
    document.body.appendChild(bar);
    document.body.style.paddingBottom = (bar.offsetHeight + 8) + 'px';
    document.getElementById('cookieConsentAccept').addEventListener('click', function () { choose('accepted'); });
    document.getElementById('cookieConsentReject').addEventListener('click', function () { choose('rejected'); });
  }
  function show() {
    if (document.body) build();
    else document.addEventListener('DOMContentLoaded', build);
  }
  document.addEventListener('click', function (e) {
    var t = e.target.closest ? e.target.closest('[data-cookie-settings]') : null;
    if (t) { e.preventDefault(); show(); }
  });
  window.mrjobsCookieSettings = show;

  var choice = saved();
  if (choice === 'accepted') loadGoogle();
  else if (choice === 'rejected') clearGoogleCookies();
  else show();
})();
