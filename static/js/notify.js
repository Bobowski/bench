// static/js/notify.js: the count of what needs you, in the tab title and on the tab's icon,
// so you see it from your editor. The top bar's live stream sets $_needs; Bench itself sends
// the desktop notifications (app/notify.py). "/" jumps to search.
window.app ??= {};

app.notify = {
  base: null,
  icon: null,

  title(n) {
    this.base ??= document.title.replace(/^\(\d+\) /, "");
    document.title = n ? `(${n}) ${this.base}` : this.base;
    this.badge(n);
  },

  // Draw the tab icon with a red dot and the count.
  badge(n) {
    const link = document.querySelector('link[rel="icon"]');
    if (!link) return;
    this.icon ??= link.href;
    if (!n) {
      link.href = this.icon;
      return;
    }
    const img = new Image();
    img.onload = () => {
      const c = document.createElement("canvas");
      c.width = c.height = 64;
      const g = c.getContext("2d");
      g.drawImage(img, 0, 0, 64, 64);
      g.fillStyle = "#e8473f";
      g.beginPath();
      g.arc(46, 18, 17, 0, Math.PI * 2);
      g.fill();
      g.fillStyle = "#fff";
      g.font = "bold 24px system-ui, sans-serif";
      g.textAlign = "center";
      g.textBaseline = "middle";
      g.fillText(n > 9 ? "9+" : String(n), 46, 19);
      link.href = c.toDataURL("image/png");
    };
    img.src = this.icon;
  },
};

document.addEventListener("keydown", (e) => {
  if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey) return;
  const t = e.target;
  if (t.closest("input, textarea, select, [contenteditable]")) return;
  const box = document.getElementById("search");
  if (box) {
    e.preventDefault();
    box.focus();
  }
});
