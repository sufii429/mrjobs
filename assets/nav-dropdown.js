/* Jobs by City dropdown: click/tap toggles it open and closed.
   Desktop mice also get hover via CSS; this handles touch + clicks. */
(function () {
  var dropdowns = document.querySelectorAll('.nav-dropdown');
  function closeAll(except) {
    Array.prototype.forEach.call(dropdowns, function (li) {
      if (li !== except) {
        li.classList.remove('open');
        var b = li.querySelector('.nav-dropdown-toggle');
        if (b) b.setAttribute('aria-expanded', 'false');
      }
    });
  }
  Array.prototype.forEach.call(dropdowns, function (li) {
    var btn = li.querySelector('.nav-dropdown-toggle');
    if (!btn) return;
    btn.addEventListener('click', function (e) {
      e.preventDefault();
      var open = li.classList.toggle('open');
      btn.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (open) closeAll(li);
    });
  });
  document.addEventListener('click', function (e) {
    var inside = false;
    Array.prototype.forEach.call(dropdowns, function (li) {
      if (li.contains(e.target)) inside = true;
    });
    if (!inside) closeAll(null);
  });
})();
