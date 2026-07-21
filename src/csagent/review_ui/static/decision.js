// Decision-form controller: reveal only the field relevant to the chosen
// decision (edit box for "edit", notes for "reject", nothing for "approve"),
// and render a live diff of the edited body against the original draft.
(function () {
  const form = document.querySelector("form[data-draft]");
  if (!form) return;
  const original = form.dataset.draft;
  const fields = {
    edit: form.querySelector('[data-field="edit"]'),
    reject: form.querySelector('[data-field="reject"]'),
  };
  const editBox = form.querySelector('textarea[name="edited_body"]');
  const diffEl = form.querySelector("[data-diff]");

  function renderDiff() {
    if (diffEl && editBox) window.csRenderDiff(original, editBox.value, diffEl);
  }

  function sync() {
    const choice = form.querySelector('input[name="decision"]:checked').value;
    for (const [name, el] of Object.entries(fields)) {
      if (el) el.hidden = name !== choice;
    }
    if (choice === "edit") renderDiff();
  }

  form.querySelectorAll('input[name="decision"]').forEach(function (r) {
    r.addEventListener("change", sync);
  });
  if (editBox) editBox.addEventListener("input", renderDiff);
  sync();
})();
