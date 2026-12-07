// static/js/eyes.js: avatars with the class av-track turn their face toward the pointer.
window.app ??= {};
app.eyes = {
  follow(evt) {
    for (const svg of document.querySelectorAll(".av-track")) {
      const r = svg.getBoundingClientRect();
      const dx = evt.clientX - (r.left + r.width / 2);
      const dy = evt.clientY - (r.top + r.height / 2);
      const d = Math.hypot(dx, dy) || 1;
      const k = Math.min(1, d / 260);
      svg.style.setProperty("--lx", ((dx / d) * 6 * k).toFixed(2) + "px");
      svg.style.setProperty("--ly", ((dy / d) * 5 * k).toFixed(2) + "px");
    }
  },
};
