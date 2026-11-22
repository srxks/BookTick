// config.NOTICE: a popup in the middle of the page, over a blurred background, when the page
// opens. It closes by itself after a few seconds; hovering or touching it keeps it open, and
// ×, a tap outside it or Esc closes it straight away.
(() => {
  const note = window.BT_NOTICE;
  if (!note || !note.body) return;

  const card = () => {
    const box = document.createElement("div");
    box.className = "bt-notice";
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-modal", "true");
    box.setAttribute("aria-labelledby", "bt-notice-title");
    box.innerHTML = '<button type="button" class="bt-notice-x" aria-label="Close">×</button>' +
      '<div class="bt-notice-head"><span class="bt-notice-posters"></span>' +
      '<b class="bt-notice-title" id="bt-notice-title"></b></div>';
    box.querySelector(".bt-notice-title").textContent = note.title || "";
    const posters = box.querySelector(".bt-notice-posters");
    (note.posters || []).forEach(([title, src]) => {  // the movies it's about, beside the title
      if (!/^https:\/\//.test(src || "")) return;
      const img = document.createElement("img");
      img.src = src;
      img.alt = title;
      img.width = 44;
      img.height = 64;
      img.onerror = () => img.remove();
      posters.appendChild(img);
    });
    if (!posters.children.length) posters.remove();
    // The body: one paragraph, or a list of them.
    (Array.isArray(note.body) ? note.body : [note.body]).forEach((text) => {
      const p = document.createElement("p");
      p.className = "bt-notice-body";
      p.textContent = text;
      box.appendChild(p);
    });
    if (note.link && /^https:\/\//.test(note.link.url || "")) {
      // The movies' posters, a line about the channel, and its link.
      const link = document.createElement("a");
      link.className = "bt-notice-card";
      link.href = note.link.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      const posters = document.createElement("span");
      posters.className = "bt-notice-posters";
      (note.link.posters || []).forEach(([title, src]) => {
        if (!/^https:\/\//.test(src || "")) return;
        const img = document.createElement("img");
        img.src = src;
        img.alt = title;
        img.width = 44;
        img.height = 64;
        img.onerror = () => img.remove();
        posters.appendChild(img);
      });
      const text = document.createElement("span");
      text.className = "bt-notice-card-text";
      const lead = document.createElement("span");
      lead.textContent = note.link.lead || "";
      const go = document.createElement("b");
      go.textContent = (note.link.text || note.link.url) + " →";
      text.append(lead, go);
      link.append(posters, text);
      box.appendChild(link);
    }
    return box;
  };

  const show = () => {
    const shade = document.createElement("div");
    shade.className = "bt-notice-shade";
    const box = card();
    shade.appendChild(box);
    document.body.appendChild(shade);
    const before = document.activeElement;
    requestAnimationFrame(() => requestAnimationFrame(() => shade.classList.add("on")));

    let held = false;
    let timer = null;
    const close = () => {
      clearTimeout(timer);
      document.removeEventListener("keydown", onKey);
      shade.classList.remove("on");
      setTimeout(() => shade.remove(), 350);
      if (before && before.focus) before.focus();
    };
    const closeIn = (ms) => {
      clearTimeout(timer);
      timer = setTimeout(() => { if (!held) close(); }, ms);
    };
    const onKey = (e) => { if (e.key === "Escape") close(); };
    document.addEventListener("keydown", onKey);
    shade.addEventListener("click", (e) => { if (e.target === shade) close(); });  // a tap outside the card
    box.addEventListener("mouseenter", () => { held = true; clearTimeout(timer); });
    box.addEventListener("mouseleave", () => { held = false; closeIn(1500); });
    box.addEventListener("touchstart", () => { held = true; clearTimeout(timer); }, { passive: true });
    box.addEventListener("touchend", () => { held = false; closeIn(5000); }, { passive: true });
    box.querySelector(".bt-notice-x").addEventListener("click", close);
    box.querySelector(".bt-notice-x").focus({ preventScroll: true });
    closeIn((note.seconds || 3) * 1000);
  };
  const start = () => setTimeout(show, 700);  // once the page has started drawing
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
})();
