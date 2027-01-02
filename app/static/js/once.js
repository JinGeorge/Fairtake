// Stops a double click from sending a form twice. Forms work without it.
(function () {
  function release(form) {
    delete form.dataset.sent;
    form.querySelectorAll("button[type=submit]").forEach(function (b) { b.removeAttribute("aria-disabled"); });
  }
  document.querySelectorAll("form[data-once]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (event.defaultPrevented) return; // another script kept the form open
      if (form.dataset.sent) { event.preventDefault(); return; }
      form.dataset.sent = "yes";
      form.querySelectorAll("button[type=submit]").forEach(function (b) { b.setAttribute("aria-disabled", "true"); });
      setTimeout(function () { release(form); }, 10000); // the page is still here: allow another try
    });
  });
  // Coming back with the browser's Back button.
  window.addEventListener("pageshow", function () { document.querySelectorAll("form[data-once]").forEach(release); });
})();
