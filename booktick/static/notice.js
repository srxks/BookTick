// config.NOTICE: a note that slides in at the top of the page when it opens and hides itself
// after a few seconds. Hovering or touching it keeps it up; the × closes it.
(() => {
  const note = window.BT_NOTICE;
  if (!note || !note.body) return;
  const show = () => {
    const box = document.createElement("div");
    box.className = "bt-notice";
    box.setAttribute("role", "status");
    box.setAttribute("aria-live", "polite");
    box.innerHTML = '<button type="button" class="bt-notice-x" aria-label="Close">×</button>' +
      '<b class="bt-notice-title"></b><p class="bt-notice-body"></p>';
    box.querySelector(".bt-notice-title").textContent = note.title || "";
    box.querySelector(".bt-notice-body").textContent = note.body;
    if (note.link && /^https:\/\//.test(note.link.url || "")) {
      // A card: the movies' posters, a line about the channel, and its link.
      const card = document.createElement("a");
      card.className = "bt-notice-card";
      card.href = note.link.url;
      card.target = "_blank";
      card.rel = "noopener noreferrer";
      const posters = document.createElement("span");
      posters.className = "bt-notice-posters";
      (note.link.posters || []).forEach(([title, src]) => {
        if (!/^https:\/\//.test(src || "")) return;
        const img = document.createElement("img");
        img.src = src;
        img.alt = title;
        img.width = 40;
        img.height = 58;
        img.loading = "eager";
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
      card.append(posters, text);
      box.appendChild(card);
    }
    document.body.appendChild(box);
    requestAnimationFrame(() => requestAnimationFrame(() => box.classList.add("on")));

    let held = false;
    let timer = null;
    const hide = () => {
      clearTimeout(timer);
      box.classList.remove("on");
      setTimeout(() => box.remove(), 400);
    };
    const hideIn = (ms) => {
      clearTimeout(timer);
      timer = setTimeout(() => { if (!held) hide(); }, ms);
    };
    box.addEventListener("mouseenter", () => { held = true; clearTimeout(timer); });
    box.addEventListener("mouseleave", () => { held = false; hideIn(1500); });
    box.addEventListener("touchstart", () => { held = true; clearTimeout(timer); }, { passive: true });
    box.addEventListener("touchend", () => { held = false; hideIn(5000); }, { passive: true });
    box.querySelector(".bt-notice-x").addEventListener("click", hide);
    hideIn((note.seconds || 3) * 1000);
  };
  const start = () => setTimeout(show, 700);  // once the page has started drawing
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
})();
