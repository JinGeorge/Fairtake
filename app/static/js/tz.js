// Preselect the browser's UTC offset on the new-poll form. Optional: without
// it the form defaults to UTC and still works.
(function () {
  var select = document.querySelector("[data-tz-default]");
  if (!select) return;
  if (select.value !== "+00:00") return; // the organiser already chose (or the form was re-shown)
  var minutes = -new Date().getTimezoneOffset();
  var sign = minutes >= 0 ? "+" : "-";
  var abs = Math.abs(minutes);
  var pad = function (n) { return (n < 10 ? "0" : "") + n; };
  var value = sign + pad(Math.floor(abs / 60)) + ":" + pad(abs % 60);
  for (var i = 0; i < select.options.length; i++) {
    if (select.options[i].value === value) { select.value = value; return; }
  }
})();
