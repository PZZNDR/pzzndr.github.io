// Shared behaviour for all pages.
(function () {
  // Footer year
  document.querySelectorAll('.js-year').forEach(function (el) { el.textContent = new Date().getFullYear(); });

  // Email assembled at runtime (reduces spam harvesting)
  document.querySelectorAll('.js-mail').forEach(function (a) {
    var m = 'andrea.pozzer' + '@' + 'mpic.de';
    a.href = 'mailto:' + m; a.textContent = m;
  });

  // Highlight current page in the navigation
  var here = location.pathname.split('/').pop() || 'index.html';
  document.querySelectorAll('nav a').forEach(function (a) {
    if (a.getAttribute('href') === here) a.setAttribute('aria-current', 'page');
  });

  // Mobile menu
  var btn = document.querySelector('.menu-btn'), nav = document.querySelector('header.nav nav');
  if (btn && nav) btn.addEventListener('click', function () {
    var open = nav.classList.toggle('open'); btn.setAttribute('aria-expanded', open);
  });

  // Picture slots: if an image file is missing, show a labelled placeholder
  // telling you which file to add to the images/ folder.
  var icon = '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m21 16-5-5-8 8"/></svg>';
  function placeholder(img) {
    var d = document.createElement('div');
    d.className = 'ph-empty';
    d.innerHTML = icon + '<span>' + (img.alt || 'Picture') + '</span><code>' + img.getAttribute('src') + '</code>';
    img.replaceWith(d);
  }
  document.querySelectorAll('img').forEach(function (img) {
    if (img.complete && img.naturalWidth === 0) placeholder(img);
    else img.addEventListener('error', function () { placeholder(img); });
  });
})();
