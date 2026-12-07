// static/js/popover.js: the small menus and forms that open from a button (details.popover).
//
// One open at a time; Esc or a click outside closes it; a .menu is placed with position:fixed
// next to its button, below when it fits, else above, and kept inside the window, so a
// scrolling list never clips it.
window.app ??= {};

app.popover = {
  place(box) {
    const menu = box.querySelector(":scope > .menu");
    if (!menu) return;
    const btn = box.querySelector(":scope > summary").getBoundingClientRect();
    // Stay inside the list the button lives in, so the menu never covers the message box.
    const area = (box.closest(".messages, .rail") || document.body).getBoundingClientRect();
    const lo = Math.max(area.top, 0) + 8;
    const hi = Math.min(area.bottom, innerHeight) - 8;
    if (btn.bottom < lo || btn.top > hi) {
      box.open = false; // its button scrolled out of sight
      return;
    }
    menu.style.position = "fixed";
    menu.style.bottom = "auto";
    menu.style.maxHeight = "";
    const want = Math.min(menu.scrollHeight, 320);
    const below = hi - btn.bottom - 6;
    const above = btn.top - lo - 6;
    let top;
    let room;
    if (below >= want || below >= above) {
      top = btn.bottom + 6;
      room = below;
    } else {
      room = above;
      top = btn.top - 6 - Math.min(want, room);
    }
    menu.style.maxHeight = `${Math.max(96, room)}px`;
    const left = Math.min(Math.max(12, btn.left), innerWidth - menu.offsetWidth - 12);
    menu.style.top = `${top}px`;
    menu.style.left = `${left}px`;
  },
  closeAll(except) {
    for (const d of document.querySelectorAll("details.popover[open]")) {
      if (d !== except) d.open = false;
    }
  },
};

document.addEventListener(
  "toggle",
  (e) => {
    const box = e.target;
    if (!(box instanceof HTMLDetailsElement) || !box.classList.contains("popover") || !box.open) return;
    app.popover.closeAll(box);
    app.popover.place(box);
    const first = box.querySelector(".menu button, .card-form textarea, .card-form input, .card-form select");
    if (first) first.focus({ preventScroll: true });
  },
  true,
);
document.addEventListener("pointerdown", (e) => {
  if (!e.target.closest("details.popover")) app.popover.closeAll();
});
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  const open = document.querySelector("details.popover[open]");
  if (!open) return;
  open.open = false;
  open.querySelector("summary")?.focus();
});
// A menu follows its button when the list scrolls or the window changes size.
addEventListener("resize", () => app.popover.closeAll());
document.addEventListener(
  "scroll",
  () => {
    const open = document.querySelector("details.popover[open]");
    if (open) app.popover.place(open);
  },
  true,
);
