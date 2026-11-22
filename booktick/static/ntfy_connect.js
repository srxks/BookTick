// ntfy without any setup: when someone taps "Send test alert" or "Start watching" (or "Save
// changes") with an ntfy topic but no ntfy key yet, this browser first makes a free ntfy account
// with a random username and password and asks ntfy for a key, puts the key in the form's hidden
// ntfy key field, then lets the tap go ahead. Only the key reaches BookTick; nobody ever needs the
// username or password, and they aren't kept anywhere. The key makes ntfy count that person's
// alerts against their own free allowance instead of BookTick's shared one.
(() => {
  const NTFY = "https://ntfy.sh";
  // Plain-text bodies (ntfy reads the JSON anyway): the browser then asks ntfy nothing first, which
  // matters because ntfy turns that question away when the link carries a login (?auth=).
  const plain = { "Content-Type": "text/plain" };
  const b64 = (s) => btoa(unescape(encodeURIComponent(s)));
  const b64url = (s) => b64(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  const random = (n) => Array.from(crypto.getRandomValues(new Uint8Array(n)),
                                   (b) => "abcdefghijkmnpqrstuvwxyz23456789"[b % 32]).join("");
  const field = (id) => document.querySelector(`#${id} input, #${id} textarea`);
  const say = (text, tone) => {
    const el = document.querySelector("[data-bt-ntfy-status]");
    if (el) { el.textContent = text; el.dataset.tone = tone || ""; }
  };

  // This browser's ntfy key, kept here and used for all its watchers: one account per browser.
  // A new one is made only when there's none yet, or the old one's messages for today are nearly
  // used up (the card says so: data-bt-ntfy-low, below).
  const STORE = "booktick-ntfy-key";
  const stored = () => { try { return localStorage.getItem(STORE) || ""; } catch (e) { return ""; } };
  const remember = (key) => { try { localStorage.setItem(STORE, key); } catch (e) {} };
  const browserKey = async () => {
    const kept = stored();
    if (/^tk_[A-Za-z0-9]{8,64}$/.test(kept)) return kept;
    const key = await makeKey();
    remember(key);
    return key;
  };

  // A new free ntfy account and its key. Resolves to the key, or throws with what to tell them.
  const makeKey = async () => {
    for (let attempt = 0; attempt < 2; attempt++) {
      const user = "booktick-" + random(10);
      const pass = random(24);
      const signup = await fetch(`${NTFY}/v1/account`, {
        method: "POST", headers: plain, body: JSON.stringify({ username: user, password: pass }),
      });
      if (signup.status === 409) continue;  // that random name was taken: another one
      if (signup.status === 429) throw new Error("ntfy is busy right now. Try again in a few minutes.");
      if (!signup.ok) throw new Error(`ntfy didn't make the account (${signup.status}). Try again in a moment.`);
      const auth = b64url("Basic " + b64(user + ":" + pass));  // ntfy's ?auth=: the Authorization header, base64url'd
      const res = await fetch(`${NTFY}/v1/account/token?auth=${auth}`, {
        method: "POST", headers: plain, body: JSON.stringify({ label: "BookTick" }),
      });
      if (!res.ok) throw new Error(`ntfy didn't give a key (${res.status}). Try again in a moment.`);
      const key = (await res.json()).token || "";
      if (!/^tk_/.test(key)) throw new Error("ntfy didn't send a key back. Try again in a moment.");
      return key;
    }
    throw new Error("Couldn't set up ntfy just now. Try again in a moment.");
  };

  // A card paused for ntfy (catchup.pause_unreachable): its Resume makes the key, then hands it to
  // BookTick with the card's own action channel (BT.send in app.js), which saves it and resumes.
  document.addEventListener("click", async (e) => {
    const button = e.target.closest && e.target.closest("[data-bt-ntfy-resume]");
    if (!button || button.disabled) return;
    e.preventDefault();
    const label = button.querySelector("span");
    const was = label ? label.textContent : "";
    button.disabled = true;
    if (label) label.textContent = "Setting up ntfy…";
    try {
      const key = await browserKey();
      const card = button.closest(".bt-card");
      if (card) card.classList.add("is-busy");
      window.BookTick.send("ntfyresume-" + key, button.getAttribute("data-bt-ntfy-resume"));
    } catch (err) {
      if (label) label.textContent = "Couldn't reach ntfy. Tap to try again";
      setTimeout(() => { if (label) label.textContent = was; }, 6000);
    } finally {
      button.disabled = false;
    }
  });

  let busy = false;
  let letThrough = null;  // the button whose next click goes ahead (after the key is in)
  document.addEventListener("click", async (e) => {
    const button = e.target.closest && e.target.closest("#bt-test-btn, #bt-save-btn");
    if (!button) return;
    if (letThrough === button) { letThrough = null; return; }
    const topic = field("bt-ntfy");
    const key = field("bt-ntfy-token");
    if (!topic || !key || !topic.value.trim() || key.value.trim()) return;  // no ntfy, or a key already
    e.preventDefault();
    e.stopImmediatePropagation();  // hold the tap until the key is in
    if (busy) return;
    busy = true;
    say("Setting up ntfy for you…");
    try {
      key.value = await browserKey();
      key.dispatchEvent(new Event("input", { bubbles: true }));  // tells Gradio the value changed
      say("✓ ntfy is set up.", "ok");
      setTimeout(() => { letThrough = button; button.click(); }, 300);  // once Gradio has the key
    } catch (err) {
      say(err && err.message && !/fetch/i.test(err.message) ? err.message
        : "Couldn't reach ntfy just now. Check your connection and try again.", "err");
    } finally {
      busy = false;
    }
  }, true);  // capture: runs before Gradio's own click handler

  // One of this person's own cards says its key is nearly used up for today: make a new free
  // account and hand its key to BookTick, which swaps it in for all their watchers that used the
  // old one. Once per visit, and never while another setup is running.
  let swapped = false;
  setInterval(async () => {
    const card = document.querySelector("[data-bt-ntfy-low]");
    if (!card || swapped || busy) return;
    swapped = true;
    try {
      const key = await makeKey();
      remember(key);
      window.BookTick.send("ntfyswap-" + key, card.getAttribute("data-bt-ntfy-low"));
    } catch (e) {
      swapped = false;  // ntfy didn't answer: try again in a bit
    }
  }, 5000);
})();
