const COPIED_MS = 1500;
const CONFIRM_MS = 4000;
const seen = new Set();
let firstLoad = true;
let leaving;

Idiomorph.defaults.callbacks.beforeNodeMorphed = (node) => !node.matches?.("input, textarea, select, dialog[open], [data-armed]");

function flash(button, label, outcome) {
  button.textContent = label;
  button.dataset.flash = outcome;
  setTimeout(() => {
    button.textContent = "Copy";
    delete button.dataset.flash;
  }, COPIED_MS);
}

document.addEventListener("click", (event) => {
  const copy = event.target.closest(".copy");
  if (!copy) return;
  navigator.clipboard.writeText(copy.previousElementSibling.textContent).then(
    () => flash(copy, "Copied", "ok"),
    () => flash(copy, "Copy failed", "failed"),
  );
});

let armed;
let disarm;

function reset() {
  if (!armed) return;
  armed.textContent = armed.dataset.label;
  delete armed.dataset.armed;
  clearTimeout(disarm);
  armed = undefined;
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-confirm]");
  if (button && button === armed) return reset();
  reset();
  if (!button) return;
  event.preventDefault();
  button.dataset.label = button.textContent;
  button.dataset.armed = "";
  button.textContent = button.dataset.confirm;
  armed = button;
  disarm = setTimeout(reset, CONFIRM_MS);
});

document.addEventListener("click", (event) => {
  const task = event.target.closest(".task");
  if (event.target.closest(".ask")) task.querySelector("dialog").showModal();
  if (event.target.closest(".cancel")) event.target.closest("dialog").close();
});

document.addEventListener("change", ({ target }) => {
  if (target.type !== "file") return;
  const label = target.previousElementSibling;
  label.textContent = [...target.files].map((file) => file.name).join(", ") || label.dataset.empty;
});

document.addEventListener("htmx:beforeRequest", ({ detail }) => {
  const task = detail.elt.closest(".task");
  leaving = task && { task, next: (task.nextElementSibling ?? task.previousElementSibling)?.id };
});

document.addEventListener("htmx:afterRequest", ({ detail }) => {
  if (detail.successful && leaving?.next && !leaving.task.isConnected) location.replace(`#${leaving.next}`);
  const error = detail.elt.closest(".task")?.querySelector(".error");
  if (error) error.textContent = detail.successful ? "" : detail.xhr.responseText || "Not sent.";
  if (detail.successful && detail.target.id === "inbox") detail.elt.closest("form")?.reset();
  if (detail.successful) detail.elt.closest("form")?.querySelector("dialog")?.close();
});

function announce() {
  const tasks = [...document.querySelectorAll(".task")];
  document.title = tasks.length ? `(${tasks.length}) Tasks` : "Tasks";
  const notify = !firstLoad && window.Notification?.permission === "granted";
  for (const { dataset } of tasks) {
    if (seen.has(dataset.batch)) continue;
    seen.add(dataset.batch);
    if (notify) new Notification(dataset.alert, { tag: dataset.batch });
  }
  firstLoad = false;
}

document.addEventListener("htmx:afterSettle", announce);
document.addEventListener("DOMContentLoaded", () => {
  announce();
  const enable = document.getElementById("enable-notifications");
  enable.hidden = window.Notification?.permission !== "default";
  enable.onclick = () => Notification.requestPermission().then(() => (enable.hidden = true));
});
