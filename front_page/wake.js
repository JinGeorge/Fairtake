// Wakes the live demo, which sleeps when nobody uses it, and says when it is ready.
// Stops after a few minutes, so a forgotten tab doesn't keep it awake.
(function () {
  var line = document.querySelector("[data-wake]");
  if (!line) return;
  var health = line.dataset.wake + "/healthz";
  var started = Date.now(), slowMs = 4000, giveUpMs = 180000;

  function say(text) { if (line.textContent !== text) line.textContent = text; }
  function check() {
    var stop = new AbortController();
    var timer = setTimeout(function () { stop.abort(); }, 60000);
    fetch(health, { cache: "no-store", credentials: "omit", signal: stop.signal })
      .then(function (r) { if (!r.ok) throw new Error("not ready"); return r.text(); })
      .then(function (text) { if (text !== "ok") throw new Error("not ready"); say("The demo is ready."); })
      .catch(function () {
        if (Date.now() - started > giveUpMs) say("The demo isn't answering right now. The report below works without it.");
        else setTimeout(check, 3000);
      })
      .finally(function () { clearTimeout(timer); });
  }
  setTimeout(function () {
    if (line.textContent.indexOf("ready") < 0) say("Waking the demo. This can take a minute or two, so have a look at the report below.");
  }, slowMs);
  check();
})();
