// Small progressive enhancements. Every form still works without this file.
(function () {
  "use strict";

  // Textareas marked data-autogrow start as one line and grow with each Enter.
  function fit(el) {
    var max = Math.round(window.innerHeight * 0.6);
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, max) + "px";
    el.style.overflowY = el.scrollHeight > max ? "auto" : "hidden";
  }

  // data-count-target="id" + data-count-mode="lines|words" + data-count-unit="student"
  function count(el) {
    var out = document.getElementById(el.dataset.countTarget);
    if (!out) return;
    var text = el.value, n;
    if (el.dataset.countMode === "words") {
      n = text.trim() ? text.trim().split(/\s+/).length : 0;
    } else {
      n = text.split("\n").filter(function (line) { return line.trim() !== ""; }).length;
    }
    var unit = el.dataset.countUnit || "item";
    out.textContent = n + " " + unit + (n === 1 ? "" : "s");
    var min = parseInt(el.dataset.countMin || "0", 10);
    out.classList.toggle("count-low", min > 0 && n > 0 && n < min);
  }

  document.querySelectorAll("textarea").forEach(function (el) {
    var grow = el.hasAttribute("data-autogrow");
    var counts = el.hasAttribute("data-count-target");
    if (!grow && !counts) return;
    function update() {
      if (grow) fit(el);
      if (counts) count(el);
    }
    el.addEventListener("input", update);
    window.addEventListener("resize", update);
    update();
  });

  // "Select all" checkbox for a group: <input type="checkbox" data-select-all="group">
  document.querySelectorAll("[data-select-all]").forEach(function (master) {
    var boxes = document.querySelectorAll('input[type="checkbox"][data-group="' + master.dataset.selectAll + '"]');
    master.addEventListener("change", function () {
      boxes.forEach(function (box) { box.checked = master.checked; });
    });
  });

  document.querySelectorAll("form[data-delete-confirm]").forEach(function (form) {
    var checkbox = form.querySelector('input[type="checkbox"][name="confirm_delete"]');
    var button = form.querySelector('button[type="submit"]');
    if (!checkbox || !button) return;

    function updateButton() {
      button.disabled = !checkbox.checked;
    }

    checkbox.addEventListener("change", updateButton);
    form.addEventListener("submit", function (event) {
      if (!checkbox.checked || !window.confirm(form.dataset.deleteConfirm)) {
        event.preventDefault();
      }
    });
    updateButton();
  });
})();
