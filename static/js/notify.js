// static/js/notify.js: the count of what needs you, in the tab title and on the tab's icon.
// The top bar's live stream sets $_needs and $_bell (the newest notification); after you
// press "Allow in this browser", this tab shows each new one with the Notification API.
// Bench itself sends the desktop and phone notifications (app/notify.py). "/" jumps to search.
window.app ??= {};

app.notify = {
  base: null,
  icon: null,
  KEY: "bench-bell",

  // Opt in: ask the browser once. The last notification shown is kept per browser, so two
  // open tabs do not show the same one twice.
  async allow(button) {
    if (!("Notification" in window)) {
      window.dispatchEvent(new CustomEvent("bench-toast", { detail: "This browser has no notifications." }));
      return;
    }
    const answer = await Notification.requestPermission();
    const words = { granted: "Notifications on in this browser.", denied: "The browser blocks notifications for Bench." };
    window.dispatchEvent(new CustomEvent("bench-toast", { detail: words[answer] || "No answer." }));
    if (answer === "granted" && button) button.textContent = "On in this browser";
  },

  // A new notification from Bench: show it once, only when allowed.
  bell(note) {
    if (!note || !note.id || !("Notification" in window)) return;
    if (Notification.permission !== "granted") return;
    const last = Number(localStorage.getItem(this.KEY) || 0);
    if (!last) {
      localStorage.setItem(this.KEY, String(note.id)); // the first look: nothing old pops up
      return;
    }
    if (note.id <= last) return;
    localStorage.setItem(this.KEY, String(note.id));
    const n = new Notification(`Bench: ${note.title}`, { body: note.text, tag: `bench-${note.id}` });
    n.onclick = () => {
      window.focus();
      n.close();
    };
  },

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
