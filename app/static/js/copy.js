// Copy buttons: hidden without JavaScript, when selecting the text still works.
async function copyFrom(field) {
  try {
    await navigator.clipboard.writeText(field.value);
    return true;
  } catch { // blocked, or not available (a page without HTTPS)
    field.select();
    return document.execCommand("copy");
  }
}

document.querySelectorAll("[data-copy]").forEach((button) => {
  const field = document.getElementById(button.dataset.copy);
  if (!field) return;
  button.hidden = false;
  button.addEventListener("click", async () => {
    // If both ways fail, the link is left selected, ready to copy by hand.
    button.textContent = (await copyFrom(field)) ? "Copied" : "Selected";
    setTimeout(() => { button.textContent = "Copy"; }, 2000);
  });
});
