// "Connect ntfy": a free ntfy account and a key for BookTick, made right here in the browser.
// The username and password go from this browser straight to ntfy.sh (never to BookTick); only
// the key ntfy hands back is put in the form's ntfy key field, which BookTick saves with the
// watcher so its alerts count against the person's own free ntfy allowance.
(() => {
  const NTFY = "https://ntfy.sh";
  // Plain-text bodies (ntfy reads the JSON anyway): the browser then asks ntfy nothing first, which
  // matters because ntfy turns that question away when the link carries a login (?auth=).
  const b64 = (s) => btoa(unescape(encodeURIComponent(s)));
  const b64url = (s) => b64(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  const why = async (res) => {
    try {
      const body = await res.json();
      if (res.status === 429) return "ntfy says that's too many tries for now. Wait a few minutes and try again.";
      return body.error ? `ntfy said: ${body.error}` : `ntfy answered ${res.status}.`;
    } catch (e) {
      return `ntfy answered ${res.status}.`;
    }
  };

  const connect = async (button) => {
    const box = button.closest(".bt-ntfy-connect");
    const userEl = box.querySelector("[data-bt-ntfy-user]");
    const passEl = box.querySelector("[data-bt-ntfy-pass]");
    const status = box.querySelector("[data-bt-ntfy-status]");
    const say = (text, tone) => { status.textContent = text; status.dataset.tone = tone || ""; };
    // Left empty: a random username and password. Nobody needs them again: the key is what counts.
    const random = (n) => Array.from(crypto.getRandomValues(new Uint8Array(n)),
                                     (b) => "abcdefghijkmnpqrstuvwxyz23456789"[b % 32]).join("");
    const picked = Boolean(userEl.value.trim());
    const user = userEl.value.trim() || "booktick-" + random(10);
    const pass = passEl.value || random(24);
    if (picked && !passEl.value) return say("Add the password for that ntfy account too.", "err");
    if (!/^[A-Za-z0-9._@+-]{3,64}$/.test(user)) {
      return say("Usernames can use letters, numbers and . _ - (3 or more).", "err");
    }
    button.disabled = true;
    say("Connecting to ntfy…");
    // ntfy's ?auth=: the Authorization header ("Basic " + base64 of user:pass), base64url'd again.
    const auth = b64url("Basic " + b64(user + ":" + pass));
    const newKey = () => fetch(`${NTFY}/v1/account/token?auth=${auth}`, {
      method: "POST", headers: { "Content-Type": "text/plain" }, body: JSON.stringify({ label: "BookTick" }),
    });
    try {
      let res = await newKey();
      let made = false;
      if (res.status === 401) {  // no such account yet (or the wrong password): make it
        const signup = await fetch(`${NTFY}/v1/account`, {
          method: "POST", headers: { "Content-Type": "text/plain" },
          body: JSON.stringify({ username: user, password: pass }),
        });
        if (signup.status === 409) {
          return say(picked ? "That username is taken. If it's yours, check the password; or leave both empty."
                            : "Please tap Connect ntfy again.", "err");
        }
        if (!signup.ok) return say(await why(signup), "err");
        made = true;
        res = await newKey();
      }
      if (!res.ok) return say(await why(res), "err");
      const key = (await res.json()).token || "";
      if (!/^tk_/.test(key)) return say("ntfy didn't send a key back. Try again in a moment.", "err");
      const field = document.querySelector("#bt-ntfy-token input, #bt-ntfy-token textarea");
      if (field) {
        field.value = key;
        field.dispatchEvent(new Event("input", { bubbles: true }));  // tells Gradio the value changed
      }
      passEl.value = "";
      say(`✓ Connected${made ? "" : " to your ntfy account"}. Now tap Send test alert, then save.`, "ok");
    } catch (e) {
      say("Couldn't reach ntfy just now. Check your connection and try again.", "err");
    } finally {
      button.disabled = false;
    }
  };

  document.addEventListener("click", (e) => {
    const button = e.target.closest && e.target.closest("[data-bt-ntfy-connect]");
    if (button) {
      e.preventDefault();
      connect(button);
    }
  });
})();
