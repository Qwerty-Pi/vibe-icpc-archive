const promptField = document.querySelector("#agent-prompt");
const copyButton = document.querySelector("#copy-agent-prompt");
const copyStatus = document.querySelector("#copy-agent-status");

promptField.value = promptField.value.replace(promptField.dataset.origin, window.location.origin).trim();
copyButton.hidden = false;
copyButton.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(promptField.value);
    copyStatus.textContent = "Prompt copied.";
  } catch {
    promptField.focus();
    promptField.select();
    copyStatus.textContent = "Prompt selected. Use your keyboard’s copy shortcut.";
  }
});
