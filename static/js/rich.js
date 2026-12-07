// static/js/rich.js: answers you can use. A Copy button on each code block, ```mermaid drawn
// as a diagram (mermaid loads only when a page has one; a drawn diagram is kept, so a live
// repaint does not flicker), and Copy for a whole message as Markdown.
window.app ??= {};

app.rich = {
  drawn: new Map(), // diagram source -> SVG
  loading: null,
  seq: 0,

  async loadMermaid() {
    if (window.mermaid) return window.mermaid;
    this.loading ??= new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = document.querySelector('meta[name="bench-mermaid"]')?.content || "";
      s.onload = () => resolve(window.mermaid);
      s.onerror = reject;
      document.head.append(s);
    });
    const m = await this.loading;
    const dark = matchMedia("(prefers-color-scheme: dark)").matches;
    m.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      theme: dark ? "dark" : "neutral",
      fontFamily: getComputedStyle(document.body).fontFamily,
    });
    return m;
  },

  async diagrams() {
    const nodes = [...document.querySelectorAll("pre.mermaid:not([data-drawn])")];
    for (const node of nodes) {
      const src = node.textContent;
      node.dataset.drawn = "1";
      if (this.drawn.has(src)) {
        node.innerHTML = this.drawn.get(src);
        continue;
      }
      try {
        const m = await this.loadMermaid();
        const { svg } = await m.render(`mermaid-${++this.seq}`, src);
        this.drawn.set(src, svg);
        node.innerHTML = svg;
      } catch (e) {
        node.classList.add("mermaid-error");
        node.title = "This diagram has an error: it shows as text.";
      }
    }
  },

  async copy(btn, text) {
    try {
      await navigator.clipboard.writeText(text);
      const was = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(() => (btn.textContent = was), 1200);
    } catch {
      window.dispatchEvent(new CustomEvent("bench-toast", { detail: "Copy is blocked here." }));
    }
  },

  // A message as Markdown: the server keeps the text; Safari needs the promise form.
  copyMessage(btn, url) {
    const item = new ClipboardItem({
      "text/plain": fetch(url).then((r) => r.blob()),
    });
    navigator.clipboard.write([item]).then(
      () => window.dispatchEvent(new CustomEvent("bench-toast", { detail: "Copied as Markdown." })),
      () => window.dispatchEvent(new CustomEvent("bench-toast", { detail: "Copy is blocked here." })),
    );
  },
};

document.addEventListener("click", (e) => {
  const btn = e.target.closest(".code .copy");
  if (btn) app.rich.copy(btn, btn.closest(".code").querySelector("pre").innerText);
});
let pending = 0;
new MutationObserver(() => {
  cancelAnimationFrame(pending);
  pending = requestAnimationFrame(() => app.rich.diagrams());
}).observe(document.documentElement, { childList: true, subtree: true });
document.addEventListener("DOMContentLoaded", () => app.rich.diagrams());
