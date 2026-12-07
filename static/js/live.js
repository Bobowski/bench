// static/js/live.js: a row that a live stream adds after the page loads gets the class
// is-new for a moment, so you see what changed (the CSS slides it in and fades a glow).
// Rows keep their place across repaints by their id; only new ids count as new.
window.app ??= {};

app.live = {
  ready: false,
  rows: ".msg, .msg-line, .status-row, .mini-row, .task-row, .log-row, .row",

  mark(node) {
    if (!(node instanceof Element) || !node.id || !node.matches(this.rows)) return;
    node.classList.add("is-new");
    setTimeout(() => node.classList.remove("is-new"), 2000);
  },
};

new MutationObserver((changes) => {
  if (!app.live.ready) return;
  for (const change of changes) {
    for (const node of change.addedNodes) app.live.mark(node);
  }
}).observe(document.documentElement, { childList: true, subtree: true });
// The first patch of each stream repaints what the page already shows: wait for it.
addEventListener("load", () => setTimeout(() => (app.live.ready = true), 1500));
