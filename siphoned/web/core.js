/* Shared browser helpers: API calls, safe HTML, toasts, popovers, item pictures, events.
   Every screen module uses only these and window.Fmt. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);

  /* ---------- Server calls ---------- */
  // GET when body is undefined, else POST JSON. Throws Error(.offline) when nothing answers,
  // Error(.status) with the server's message when the reply is not OK.
  async function api(path, body) {
    let response;
    try {
      response = await fetch(
        path,
        body === undefined
          ? { cache: "no-store" }
          : {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(body),
              cache: "no-store",
            },
      );
    } catch (_) {
      // fetch() rejects only when nothing answers on this port.
      const error = new Error("Siphoned is not running. Double-click Siphoned.bat to start it.");
      error.offline = true;
      emit("offline", error);
      throw error;
    }
    let data;
    try {
      data = await response.json();
    } catch (_) {
      const error = new Error("Siphoned sent an unreadable reply. See data\\siphoned.log.");
      error.status = response.status;
      throw error;
    }
    if (!response.ok) {
      const error = new Error(data?.error || "Request failed (" + response.status + ").");
      error.status = response.status;
      throw error;
    }
    return data;
  }

  /* ---------- Safe HTML ---------- */
  const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ESCAPES[c]);
  class Raw {
    constructor(text) {
      this.text = String(text);
    }
    toString() {
      return this.text;
    }
  }
  const raw = (text) => new Raw(text);
  // null, undefined and false render nothing; arrays render each item; Raw stays as is.
  const part = (value) =>
    value == null || value === false
      ? ""
      : value instanceof Raw
        ? value.text
        : Array.isArray(value)
          ? value.map(part).join("")
          : esc(value);
  // html`<b>${name}</b>` escapes every value unless it is Siph.raw(...) or another html`` result.
  function html(strings, ...values) {
    let out = strings[0];
    for (let i = 0; i < values.length; i++) out += part(values[i]) + strings[i + 1];
    return new Raw(out);
  }
  // Replaces the content only when the markup changed since the last setHTML on this element,
  // so focus, selection and scroll survive polls. (The browser re-serializes innerHTML, e.g.
  // `disabled` → `disabled=""`, so comparing against innerHTML would redraw every time.)
  function setHTML(el, content) {
    const text = String(content ?? "");
    // Also redraw when other code emptied the element since.
    if (el._siphHTML !== text || (el.innerHTML === "") !== (text === "")) {
      el.innerHTML = text;
      el._siphHTML = text;
    }
    return el;
  }

  /* ---------- Toasts ---------- */
  let toastTimer = 0;
  function toast(message, { tone = "info", action = null, timeout = 6000 } = {}) {
    let box = $("toasts");
    if (!box) {
      box = document.createElement("div");
      box.id = "toasts";
      box.className = "toasts";
      box.setAttribute("aria-live", "polite");
      document.body.appendChild(box);
    }
    const el = document.createElement("div");
    el.className = "toast toast--" + tone;
    el.setAttribute("role", tone === "bad" ? "alert" : "status");
    const text = document.createElement("span");
    text.className = "toast__text";
    text.textContent = message;
    el.appendChild(text);
    const close = () => {
      clearTimeout(toastTimer);
      el.remove();
    };
    if (action) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn--sm toast__action";
      button.textContent = action.label;
      button.addEventListener("click", () => {
        close();
        action.run();
      });
      el.appendChild(button);
    }
    const dismiss = document.createElement("button");
    dismiss.type = "button";
    dismiss.className = "toast__close";
    dismiss.setAttribute("aria-label", "Close message");
    dismiss.textContent = "×";
    dismiss.addEventListener("click", close);
    el.appendChild(dismiss);
    clearTimeout(toastTimer);
    box.replaceChildren(el);
    if (timeout) toastTimer = setTimeout(() => el.remove(), timeout);
    return el;
  }

  /* ---------- Clipboard ---------- */
  async function copyText(value) {
    if (navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(value);
        return true;
      } catch (_) {}
    }
    const area = document.createElement("textarea");
    area.value = value;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.left = "-9999px";
    document.body.appendChild(area);
    area.select();
    let ok = false;
    try {
      ok = !!document.execCommand("copy");
    } catch (_) {}
    area.remove();
    return ok;
  }

  /* ---------- Two-step buttons ---------- */
  // First click arms the button for 5 s (class is-armed, label armedLabel); a second click runs run().
  // A second click within 400 ms of arming (a double-click) is ignored.
  // The label lives in a [data-label] child when present, else in the button itself.
  function armTwoStep(button, { armedLabel, run }) {
    const label = () => button.querySelector("[data-label]") || button;
    let timer = 0,
      armedAt = 0,
      original = null;
    const disarm = () => {
      clearTimeout(timer);
      timer = 0;
      button.classList.remove("is-armed");
      if (original != null) label().textContent = original;
      original = null;
    };
    button.addEventListener("click", async (event) => {
      event.preventDefault();
      if (button.getAttribute("aria-busy") === "true") return;
      if (!timer) {
        original = label().textContent;
        label().textContent = armedLabel;
        button.classList.add("is-armed");
        timer = setTimeout(disarm, 5000);
        armedAt = performance.now();
        return;
      }
      if (performance.now() - armedAt < 400) return;
      disarm();
      button.setAttribute("aria-busy", "true");
      try {
        await run();
      } catch (err) {
        if (!err?.offline) toast(err?.message || String(err), { tone: "bad" });
      } finally {
        button.removeAttribute("aria-busy");
      }
    });
    return disarm;
  }

  /* ---------- Item pictures ---------- */
  const RENDER = "https://render.albiononline.com/v1/item/";
  // Official item picture; sizes 32 (lists) and 64 (detail). Fails quietly to an empty box.
  function icon(itemId, quality, size = 32) {
    const q = Number(quality);
    const src =
      RENDER +
      encodeURIComponent(itemId) +
      ".png?size=" +
      size * 2 +
      (Number.isInteger(q) && q >= 1 && q <= 5 ? "&quality=" + q : "");
    return html`<img class="icon icon--${size}" src="${src}" width="${size}" height="${size}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer">`;
  }
  document.addEventListener(
    "error",
    (event) => {
      const el = event.target;
      if (el instanceof HTMLImageElement && el.classList.contains("icon")) el.classList.add("is-missing");
    },
    true,
  );

  /* ---------- Events ---------- */
  const listeners = {};
  function on(name, fn) {
    (listeners[name] ||= []).push(fn);
    return () => (listeners[name] = listeners[name].filter((f) => f !== fn));
  }
  function emit(name, data) {
    for (const fn of listeners[name] || []) {
      try {
        fn(data);
      } catch (err) {
        setTimeout(() => {
          throw err;
        });
      }
    }
  }

  /* ---------- Polling ---------- */
  // Runs task() now and then every ms while started, but only while the page is visible and
  // Siphoned answers. run() polls at once (e.g. after a save); during a poll it polls again after it.
  function poll(task, ms) {
    let started = false,
      timer = 0,
      running = null,
      again = false;
    const schedule = () => {
      clearTimeout(timer);
      if (started) timer = setTimeout(tick, ms);
    };
    function tick() {
      if (!started) return Promise.resolve();
      if (document.visibilityState !== "visible" || state.offline) {
        schedule();
        return Promise.resolve();
      }
      if (running) {
        again = true;
        return running;
      }
      clearTimeout(timer);
      running = (async () => {
        try {
          await task();
        } catch (err) {
          if (!err?.offline) console.warn(err);
        } finally {
          running = null;
          if (again) {
            again = false;
            tick();
          } else schedule();
        }
      })();
      return running;
    }
    document.addEventListener("visibilitychange", () => {
      if (started && document.visibilityState === "visible") tick();
    });
    on("online", () => started && tick());
    return {
      start() {
        if (started) return;
        started = true;
        tick();
      },
      stop() {
        started = false;
        clearTimeout(timer);
      },
      run: () => tick(),
    };
  }

  // fn runs ms after the last call.
  function debounce(fn, ms) {
    let timer = 0;
    const call = (...args) => {
      clearTimeout(timer);
      timer = setTimeout(() => fn(...args), ms);
    };
    call.cancel = () => clearTimeout(timer);
    return call;
  }

  /* ---------- Popovers ---------- */
  const NATIVE_POPOVER = typeof HTMLElement !== "undefined" && "togglePopover" in HTMLElement.prototype;
  const isOpen = (panel) =>
    NATIVE_POPOVER ? panel.matches(":popover-open") : panel.classList.contains("is-open");
  function place(panel) {
    const anchor = panel._anchor;
    if (!anchor) return;
    const box = anchor.getBoundingClientRect(),
      width = panel.offsetWidth,
      height = panel.offsetHeight;
    let left = Math.min(box.left, window.innerWidth - width - 8);
    let top = box.bottom + 4;
    if (top + height > window.innerHeight - 8) top = Math.max(8, box.top - height - 4);
    panel.style.left = Math.max(8, left) + "px";
    panel.style.top = top + "px";
  }
  function setExpanded(panel, open) {
    panel._anchor?.setAttribute("aria-expanded", open ? "true" : "false");
  }
  // Closed panels are hidden by base.css (.popover:not(.is-open)); both paths keep is-open in sync.
  function wire(panel) {
    if (panel._wired) return;
    panel._wired = true;
    panel.classList.add("popover");
    if (NATIVE_POPOVER) {
      panel.setAttribute("popover", "auto");
      // beforetoggle fires synchronously, so a light dismiss on pointerup is recorded before the click.
      panel.addEventListener("beforetoggle", (event) => {
        const open = event.newState === "open";
        panel.classList.toggle("is-open", open);
        if (!open) panel._closedAt = performance.now();
        setExpanded(panel, open);
      });
    } else {
      const close = () => {
        if (!isOpen(panel)) return;
        panel.classList.remove("is-open");
        panel._closedAt = performance.now();
        setExpanded(panel, false);
      };
      document.addEventListener("pointerdown", (event) => {
        if (!panel.contains(event.target) && !panel._anchor?.contains(event.target)) close();
      });
      document.addEventListener("keydown", (event) => event.key === "Escape" && close());
      panel._close = close;
    }
    const follow = () => isOpen(panel) && place(panel);
    window.addEventListener("resize", follow);
    document.addEventListener("scroll", follow, { capture: true, passive: true });
  }
  // Opens panel under button (or closes it when it is already open from that button).
  function openPopover(button, panel) {
    wire(panel);
    button.setAttribute("aria-haspopup", "true");
    if (isOpen(panel)) {
      if (NATIVE_POPOVER) panel.hidePopover();
      else panel._close();
      if (panel._anchor === button) return;
    } else if (panel._anchor === button && performance.now() - (panel._closedAt || 0) < 300) {
      return; // this click's pointerdown already closed it (light dismiss)
    }
    if (panel._anchor && panel._anchor !== button) panel._anchor.setAttribute("aria-expanded", "false");
    panel._anchor = button;
    if (NATIVE_POPOVER) panel.showPopover();
    else {
      panel.classList.add("is-open");
      setExpanded(panel, true);
    }
    place(panel);
  }
  function closePopover(panel) {
    if (!panel._wired || !isOpen(panel)) return;
    if (NATIVE_POPOVER) panel.hidePopover();
    else panel._close();
  }

  /* ---------- Theme ---------- */
  function setTheme(theme) {
    const value = theme === "light" ? "light" : "dark";
    document.documentElement.dataset.theme = value;
    document.documentElement.style.colorScheme = value;
    try {
      localStorage.setItem("siphoned.theme", value);
    } catch (_) {}
  }

  const state = { app: null, server: "west", offline: false };
  const SERVER_NAMES = { west: "Americas", europe: "Europe", east: "Asia" };

  window.Siph = {
    $,
    api,
    esc,
    html,
    raw,
    setHTML,
    toast,
    copyText,
    armTwoStep,
    icon,
    on,
    emit,
    poll,
    debounce,
    openPopover,
    closePopover,
    setTheme,
    state,
    SERVER_NAMES,
    // Each screen registers {mount(root), show(sub), hide(), sync(server)} here.
    screens: {},
  };
})();
