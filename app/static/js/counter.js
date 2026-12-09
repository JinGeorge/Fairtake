// Optional character counter for the response form. The form works without it;
// the length limit is checked on the server.
(function () {
  var box = document.getElementById("response");
  var out = document.querySelector("[data-counter]");
  if (!box || !out) return;
  var max = parseInt(box.getAttribute("data-max"), 10);
  function update() {
    // Count a newline as one character, as the server does.
    var left = max - box.value.replace(/\r\n?/g, "\n").length;
    out.textContent = left >= 0 ? left + " characters left" : -left + " characters over";
    out.classList.toggle("over", left < 0);
  }
  out.hidden = false;
  box.addEventListener("input", update);
  update();
})();
