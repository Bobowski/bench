// static/js/dictate.js: the microphone in the message boxes.
//
// A button with class "mic" and the attribute dictate="<engine>|<lang1,lang2>" sits in a form
// next to its textarea. Click it (or press ⌥Space in the textarea) to start, again to stop, Esc
// to cancel. Engine "mac": record, turn the sound into a 16 kHz WAV, POST it to /dictate (the
// Mac's on-device engine answers with text). Engine "browser": the Web Speech API, live.
// The text lands at the caret and an `input` event tells Datastar's data-bind.
window.app ??= {};

app.dictate = {
  active: null,

  config(btn) {
    const [engine, langs] = (btn.getAttribute("dictate") || "mac|").split("|");
    const list = (langs || "").split(",");
    const saved = localStorage.getItem("bench.dictate.lang");
    return { engine, list, lang: list.includes(saved) ? saved : list[0] };
  },

  // The EN/PL switch next to the microphone.
  lang(btn) {
    const mic = btn.parentElement.querySelector(".mic");
    const { list, lang } = this.config(mic);
    const next = list[(list.indexOf(lang) + 1) % list.length];
    localStorage.setItem("bench.dictate.lang", next);
    this.paintLangs();
  },

  paintLangs() {
    for (const b of document.querySelectorAll(".mic-lang")) {
      const mic = b.parentElement.querySelector(".mic");
      const lang = this.config(mic).lang;
      b.textContent = (lang || "auto").slice(0, 2).toUpperCase();
    }
  },

  key(area) {
    const btn = area.form && area.form.querySelector(".mic");
    if (btn) this.toggle(btn);
  },

  toggle(btn) {
    if (this.active) {
      if (this.active.btn === btn) this.active.stop();
      else this.active.cancel();
      return;
    }
    const area = btn.form && btn.form.querySelector("textarea");
    if (!area) return;
    const { engine, lang } = this.config(btn);
    (engine === "browser" ? this.live : this.record).call(this, btn, area, lang);
  },

  paint(btn, state, label) {
    btn.classList.toggle("rec", state === "rec");
    btn.classList.toggle("busy", state === "busy");
    btn.setAttribute("aria-pressed", state === "rec" ? "true" : "false");
    const time = btn.querySelector(".mic-time");
    if (time) time.textContent = label || "";
    if (!state) btn.style.removeProperty("--level");
  },

  toast(message) {
    window.dispatchEvent(new CustomEvent("bench-toast", { detail: message }));
  },

  insert(area, text) {
    if (!text) return;
    const start = area.selectionStart ?? area.value.length;
    const end = area.selectionEnd ?? start;
    const before = area.value.slice(0, start);
    const after = area.value.slice(end);
    const gap = before && !/\s$/.test(before) ? " " : "";
    area.value = before + gap + text + after;
    const caret = (before + gap + text).length;
    area.setSelectionRange(caret, caret);
    area.dispatchEvent(new Event("input", { bubbles: true }));
    area.focus();
  },

  // Engine "mac": record here, transcribe on this Mac.
  async record(btn, area, lang) {
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      });
    } catch {
      this.toast("Allow the microphone for Bench in the browser to dictate.");
      return;
    }
    const rec = new MediaRecorder(stream);
    const chunks = [];
    rec.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    const meter = new AudioContext();
    const analyser = meter.createAnalyser();
    analyser.fftSize = 512;
    meter.createMediaStreamSource(stream).connect(analyser);
    const wave = new Uint8Array(analyser.fftSize);
    const began = performance.now();
    let frame = 0;
    let keep = true;
    const tick = () => {
      analyser.getByteTimeDomainData(wave);
      let sum = 0;
      for (const v of wave) sum += (v - 128) * (v - 128);
      const level = Math.min(1, Math.sqrt(sum / wave.length) / 40);
      btn.style.setProperty("--level", level.toFixed(2));
      const s = Math.floor((performance.now() - began) / 1000);
      this.paint(btn, "rec", `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`);
      if (s >= 240) return this.active && this.active.stop(); // 4 minutes at most
      frame = requestAnimationFrame(tick);
    };
    const finish = () => {
      cancelAnimationFrame(frame);
      stream.getTracks().forEach((t) => t.stop());
      meter.close();
      this.active = null;
    };
    rec.onstop = async () => {
      finish();
      if (!keep || !chunks.length) return this.paint(btn, null);
      this.paint(btn, "busy", "…");
      try {
        const wav = await this.toWav(new Blob(chunks, { type: rec.mimeType }));
        const r = await fetch(`/dictate?lang=${encodeURIComponent(lang)}`, {
          method: "POST",
          headers: { "Content-Type": "audio/wav" },
          body: wav,
        });
        const out = await r.json();
        if (!r.ok) throw new Error(out.error || "Dictation failed.");
        if (!out.text) this.toast("No words heard. Try again a little closer.");
        this.insert(area, out.text);
      } catch (e) {
        this.toast(e.message || "Dictation failed.");
      } finally {
        this.paint(btn, null);
      }
    };
    this.active = {
      btn,
      stop: () => rec.state !== "inactive" && rec.stop(),
      cancel: () => {
        keep = false;
        if (rec.state !== "inactive") rec.stop();
      },
    };
    rec.start(250);
    tick();
  },

  // Engine "browser": the browser's speech service, words appear as you speak.
  live(btn, area, lang) {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) return this.toast("This browser has no speech service: set dictation to mac.");
    const r = new SR();
    r.lang = lang || navigator.language;
    r.continuous = true;
    r.interimResults = true;
    const start = area.selectionStart ?? area.value.length;
    const before = area.value.slice(0, start);
    const after = area.value.slice(area.selectionEnd ?? start);
    const gap = before && !/\s$/.test(before) ? " " : "";
    let keep = true;
    r.onresult = (e) => {
      let text = "";
      for (const res of e.results) text += res[0].transcript;
      area.value = before + gap + text.trim() + after;
      area.dispatchEvent(new Event("input", { bubbles: true }));
    };
    r.onerror = (e) => e.error !== "aborted" && this.toast(`Dictation: ${e.error}`);
    r.onend = () => {
      if (!keep) {
        area.value = before + after;
        area.dispatchEvent(new Event("input", { bubbles: true }));
      }
      this.active = null;
      this.paint(btn, null);
      area.focus();
    };
    this.active = {
      btn,
      stop: () => r.stop(),
      cancel: () => {
        keep = false;
        r.abort();
      },
    };
    this.paint(btn, "rec", "live");
    r.start();
  },

  // Any recording -> mono 16 kHz 16-bit WAV, which the Mac's engine reads.
  async toWav(blob) {
    const ctx = new AudioContext();
    const audio = await ctx.decodeAudioData(await blob.arrayBuffer());
    await ctx.close();
    const rate = 16000;
    const off = new OfflineAudioContext(1, Math.max(1, Math.ceil(audio.duration * rate)), rate);
    const src = off.createBufferSource();
    src.buffer = audio;
    src.connect(off.destination);
    src.start();
    const pcm = (await off.startRendering()).getChannelData(0);
    const out = new DataView(new ArrayBuffer(44 + pcm.length * 2));
    const text = (at, s) => [...s].forEach((c, i) => out.setUint8(at + i, c.charCodeAt(0)));
    text(0, "RIFF");
    out.setUint32(4, 36 + pcm.length * 2, true);
    text(8, "WAVEfmt ");
    out.setUint32(16, 16, true);
    out.setUint16(20, 1, true);
    out.setUint16(22, 1, true);
    out.setUint32(24, rate, true);
    out.setUint32(28, rate * 2, true);
    out.setUint16(32, 2, true);
    out.setUint16(34, 16, true);
    text(36, "data");
    out.setUint32(40, pcm.length * 2, true);
    for (let i = 0; i < pcm.length; i++) {
      const v = Math.max(-1, Math.min(1, pcm[i]));
      out.setInt16(44 + i * 2, v < 0 ? v * 0x8000 : v * 0x7fff, true);
    }
    return new Blob([out], { type: "audio/wav" });
  },
};

window.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && app.dictate.active) app.dictate.active.cancel();
});
document.addEventListener("DOMContentLoaded", () => app.dictate.paintLangs());
