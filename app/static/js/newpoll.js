// Turns the new-poll form into three steps with a review at the end. Optional:
// without it, all the fields show on one page. The server checks everything again.
(function () {
  var form = document.querySelector("[data-new-poll]");
  if (!form) return;
  var steps = Array.from(form.querySelectorAll("[data-step]"));
  var markers = Array.from(document.querySelectorAll("[data-steps] li"));
  var field = function (id) { return document.getElementById(id); };
  var show = function (name) { return form.querySelector('[data-show="' + name + '"]'); };
  var min = Number(form.dataset.min), max = Number(form.dataset.max), maxSubs = Number(form.dataset.maxSubs);
  var current = 0;

  // -- sub-questions: one box each, kept in step with the real field ----------
  var subsField = field("sub_questions");
  var list = document.createElement("ul");
  var add = document.createElement("button");
  list.className = "sub-list";
  add.type = "button";
  add.className = "button secondary";

  function subs() {
    return subsField.value.split("\n").map(function (s) { return s.trim(); }).filter(Boolean);
  }
  function syncSubs() {
    var boxes = Array.from(list.querySelectorAll("input"));
    subsField.value = boxes.map(function (b) { return b.value.trim(); }).filter(Boolean).join("\n");
    boxes.forEach(function (b, i) {
      b.setAttribute("aria-label", "Sub-question " + (i + 1));
      b.nextSibling.setAttribute("aria-label", "Remove sub-question " + (i + 1));
    });
    add.hidden = boxes.length >= maxSubs;
    add.textContent = boxes.length ? "Add another" : "Add a sub-question";
  }
  function addSub(value) {
    var item = document.createElement("li"), box = document.createElement("input"), remove = document.createElement("button");
    box.type = "text";
    box.maxLength = field("question").maxLength;
    box.value = value;
    box.addEventListener("input", syncSubs);
    remove.type = "button";
    remove.className = "button quiet";
    remove.textContent = "Remove";
    remove.addEventListener("click", function () {
      item.remove();
      syncSubs();
      add.focus();
    });
    item.append(box, remove);
    list.append(item);
    syncSubs();
    return box;
  }
  add.addEventListener("click", function () { addSub("").focus(); });
  var label = form.querySelector("[data-subs] label");
  var heading = document.createElement("p");
  heading.className = "label";
  heading.id = "subs-label";
  heading.innerHTML = 'Sub-questions <span class="optional">(optional, up to ' + maxSubs + ")</span>";
  list.setAttribute("aria-labelledby", "subs-label");
  label.replaceWith(heading);
  subsField.hidden = true;
  subsField.after(list);
  form.querySelector("[data-subs]").append(add);
  subs().forEach(addSub); // may be more than the limit after an error: show them all
  syncSubs();

  // -- email addresses: count them as they are typed ----------------------------
  // The same reading as parse_addresses in app/members.py.
  var likeAddress = /[^\s,;<>"()[\]]*@[^\s,;<>"()[\]]*/g;
  var isAddress = /^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(\.[a-z0-9-]+)+$/;
  var headings = ["email", "emails", "e-mail", "email address", "email addresses"];
  var byEmail = function () { return field("by-email").checked; };
  var byAnyone = function () { return field("by-anyone").checked; };

  function readAddresses() {
    var found = new Set(), problem = "";
    field("addresses").value.split("\n").forEach(function (line) {
      var plain = line.replace(/^[\s,;"]+|[\s,;"]+$/g, "");
      if (!plain || headings.includes(plain.toLowerCase())) return;
      var candidates = line.match(likeAddress);
      if (!candidates) { problem = problem || "“" + plain.slice(0, 80) + "” has no email address in it."; return; }
      candidates.forEach(function (c) {
        var address = c.replace(/^mailto:/, "").replace(/\.+$/, "").toLowerCase();
        if (isAddress.test(address)) found.add(address);
        else problem = problem || "“" + c.slice(0, 80) + "” isn't an email address.";
      });
    });
    return { count: found.size, problem: problem };
  }
  var people = function (n) { return n + (n === 1 ? " person" : " people"); };
  var countLine = form.querySelector("[data-count]");
  function showCount() {
    var n = readAddresses().count;
    countLine.hidden = n === 0;
    countLine.textContent = people(n) + " on the list" + (n < min ? ". Add at least " + (min - n) + " more." : ".");
  }
  field("addresses").addEventListener("input", showCount);
  showCount();

  // -- checks before moving on ----------------------------------------------------
  function clearProblem(input) {
    var old = field(input.id + "-problem");
    if (!old) return;
    old.remove();
    input.removeAttribute("aria-invalid");
    input.setAttribute("aria-describedby", input.dataset.described || "");
  }
  function fail(input, text) {
    clearProblem(input);
    var p = document.createElement("p");
    p.className = "field-error";
    p.id = input.id + "-problem";
    p.setAttribute("role", "alert");
    p.textContent = text;
    var anchor = input.closest(".row") || input;
    anchor.before(p);
    input.dataset.described = input.getAttribute("aria-describedby") || "";
    input.setAttribute("aria-describedby", (p.id + " " + input.dataset.described).trim());
    input.setAttribute("aria-invalid", "true");
    input.focus();
    return false;
  }
  ["question", "addresses", "links", "closes_at"].forEach(function (id) {
    field(id).addEventListener("input", function () { clearProblem(field(id)); });
  });

  function closesAt() {
    var value = field("closes_at").value;
    return value ? new Date(value + field("tz").value) : null;
  }
  var checks = [
    function () {
      return field("question").value.trim() ? true : fail(field("question"), "Please write your question.");
    },
    function () {
      if (byEmail()) {
        var read = readAddresses();
        if (read.problem) return fail(field("addresses"), read.problem);
        if (read.count < min) {
          return fail(field("addresses"), "Add at least " + min + " addresses. In a smaller group the counts could show who said what.");
        }
        if (read.count > max) return fail(field("addresses"), "A poll can have at most " + max + " addresses. This list has " + read.count + ".");
      } else if (!byAnyone()) {
        var n = field("links").valueAsNumber;
        if (!(Number.isInteger(n) && n >= min && n <= max)) {
          return fail(field("links"), "Enter a number from " + min + " to " + max + ".");
        }
      }
      if (field("closes_at").validity.badInput) return fail(field("closes_at"), "Finish the closing date and time, or clear it.");
      var closing = closesAt();
      if (closing && closing <= new Date()) return fail(field("closes_at"), "The closing time is in the past.");
      return true;
    },
  ];

  // -- the review ---------------------------------------------------------------------
  function fillReview() {
    show("question").textContent = field("question").value.trim();
    form.querySelector("[data-show-subs]").hidden = subs().length === 0;
    show("subs").replaceChildren.apply(show("subs"), subs().map(function (s) {
      var li = document.createElement("li");
      li.textContent = s;
      return li;
    }));
    var n = byEmail() ? readAddresses().count : field("links").valueAsNumber, now = byEmail() && field("email_now").checked;
    show("people").textContent =
      byAnyone() ? "Anyone with the link, once for each email address. You get the link on the next page."
      : now ? people(n) + ". Each gets an email with their link as soon as you create the poll."
      : byEmail() ? people(n) + " on your email list. Nobody is emailed until you choose to, on the poll page."
      : n + " links for you to hand out. You get them on the next page.";
    var closing = closesAt();
    show("closing").textContent = closing
      ? "Closes automatically on " + closing.toLocaleString(undefined, { dateStyle: "long", timeStyle: "short" }) + ", your time."
      : "You close the poll yourself.";
    form.querySelector("[data-create]").textContent = now ? "Create the poll and email " + people(n) : "Create the poll";
  }

  // -- moving between steps --------------------------------------------------------------
  function render(index, focus) {
    current = index;
    if (index === 2) fillReview();
    steps.forEach(function (s, i) { s.hidden = i !== index; });
    markers.forEach(function (m, i) {
      m.classList.toggle("done", i < index);
      if (i === index) m.setAttribute("aria-current", "step"); else m.removeAttribute("aria-current");
    });
    if (focus) {
      window.scrollTo(0, 0);
      steps[index].querySelector("h2").focus({ preventScroll: true });
    }
  }
  // Moves to a step, stopping at the first one before it that isn't finished.
  function go(index) {
    for (var i = 0; i < index; i++) {
      if (steps[i].hidden) render(i, false); // a problem must be on screen to be focused
      if (!checks[i]()) { history.replaceState({ step: i }, ""); return; }
    }
    history.pushState({ step: index }, "");
    render(index, true);
  }
  window.addEventListener("popstate", function (event) {
    if (event.state && typeof event.state.step === "number") render(event.state.step, true);
  });
  form.querySelectorAll("[data-next]").forEach(function (b) { b.addEventListener("click", function () { go(current + 1); }); });
  form.querySelectorAll("[data-back]").forEach(function (b) { b.addEventListener("click", function () { go(current - 1); }); });
  form.querySelectorAll("[data-go]").forEach(function (b) { b.addEventListener("click", function () { go(Number(b.dataset.go) - 1); }); });
  form.addEventListener("submit", function (event) {
    if (current < 2) { event.preventDefault(); go(current + 1); } // Enter pressed in an earlier step
  });

  form.noValidate = true; // the checks above replace the browser's, which can't reach a hidden step
  form.classList.add("stepped");
  document.querySelector("[data-steps]").hidden = false;
  form.querySelector("[data-review]").hidden = false;
  form.querySelectorAll("[data-nav]").forEach(function (n) { n.hidden = false; });
  var start = Number(form.dataset.start) - 1;
  history.replaceState({ step: start }, "");
  render(start, false);
})();
