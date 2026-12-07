// static/js/attach.js: files in every message box. Paste a screenshot, drop files on the box,
// or press the paperclip. Each file goes to POST /upload (kept in the project's inbox/), and a
// Markdown link lands at the caret: an image shows in the message, and the agent gets the path.
window.app ??= {};

app.attach = {
  // The paperclip: a hidden file picker next to the textarea.
  pick(btn) {
    const area = btn.closest("form").querySelector("textarea");
    const input = document.createElement("input");
    input.type = "file";
    input.multiple = true;
    input.onchange = () => this.upload([...input.files], area);
    input.click();
  },

  async upload(files, area) {
    if (!files.length || !area) return;
    const form = area.closest("form");
    const project = form?.dataset.project ?? "";
    form?.classList.add("uploading");
    try {
      for (const file of files) {
        if (file.size > 25 * 1024 * 1024) {
          this.toast(`${file.name} is larger than 25 MB.`);
          continue;
        }
        const name = file.name && file.name !== "image.png" ? file.name : this.shotName(file);
        const q = new URLSearchParams({ name, project });
        const r = await fetch(`/upload?${q}`, { method: "POST", body: file });
        const out = await r.json().catch(() => ({}));
        if (!r.ok) {
          this.toast(out.error || "The file could not be added.");
          continue;
        }
        const link = out.image ? `![${out.name}](${out.url})` : `[${out.name}](${out.url})`;
        app.dictate.insert(area, (area.value && !area.value.endsWith("\n") ? "\n" : "") + link + "\n");
      }
    } finally {
      form?.classList.remove("uploading");
    }
  },

  shotName(file) {
    const ext = (file.type.split("/")[1] || "png").replace("jpeg", "jpg");
    const t = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return `screenshot-${t.getFullYear()}-${pad(t.getMonth() + 1)}-${pad(t.getDate())}-${pad(t.getHours())}${pad(t.getMinutes())}${pad(t.getSeconds())}.${ext}`;
  },

  toast(message) {
    window.dispatchEvent(new CustomEvent("bench-toast", { detail: message }));
  },

  box(target) {
    return target?.closest?.("form[data-attach]");
  },
};

// Paste a file (a screenshot) into a message box.
document.addEventListener("paste", (e) => {
  const form = app.attach.box(e.target);
  const files = [...(e.clipboardData?.files || [])];
  if (!form || !files.length) return;
  e.preventDefault();
  app.attach.upload(files, form.querySelector("textarea"));
});
// Drop files on a message box.
document.addEventListener("dragover", (e) => {
  const form = app.attach.box(e.target);
  if (!form || ![...(e.dataTransfer?.types || [])].includes("Files")) return;
  e.preventDefault();
  form.classList.add("drop-here");
});
document.addEventListener("dragleave", (e) => {
  const form = app.attach.box(e.target);
  if (form && !form.contains(e.relatedTarget)) form.classList.remove("drop-here");
});
document.addEventListener("drop", (e) => {
  const form = app.attach.box(e.target);
  if (!form || !e.dataTransfer?.files?.length) return;
  e.preventDefault();
  form.classList.remove("drop-here");
  app.attach.upload([...e.dataTransfer.files], form.querySelector("textarea"));
});
