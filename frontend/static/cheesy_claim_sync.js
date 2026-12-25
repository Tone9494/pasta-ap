(function () {
  const initializedForms = new WeakSet();
  const pollDelay = 1500;

  async function fetchData(url, options = {}) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(url, {
        credentials: "same-origin", cache: "no-store", redirect: "error",
        signal: controller.signal, ...options,
      });
      if (!response.ok) throw new Error("Request failed");
      return options.headers ? await response.json() : await response.text();
    } finally {
      window.clearTimeout(timer);
    }
  }

  async function readStatus(url, form = null) {
    const options = { headers: { Accept: "application/json" } };
    if (form) {
      options.method = "POST";
      options.body = new FormData(form);
    }
    const data = await fetchData(url, options);
    if (!data.ok) throw new Error("Sync unavailable");
    return data;
  }

  async function refreshResults() {
    const output = document.getElementById("roundup_output");
    const target = output || document.querySelector("[data-cheesy-results]");
    if (!target) return;
    const options = {};
    if (output) {
      options.method = "POST";
      options.body = new FormData(output.closest("form"));
    }
    const html = await fetchData(window.location.href, options);
    const page = new DOMParser().parseFromString(html, "text/html");
    const fresh = page.querySelector(output ? "#roundup_output" : "[data-cheesy-results]");
    if (!fresh) throw new Error("Missing sync results");
    // Keep the roundup controls and the copy button's reference to the output.
    if (output) output.textContent = fresh.textContent;
    else target.replaceChildren(...fresh.childNodes);
  }

  function renderTime(element, state) {
    const timestamp = Date.parse(state.last_sync);
    if (!Number.isFinite(timestamp)) {
      element.textContent = state.linked ? "Last sync unknown" : "Never synced";
      element.removeAttribute("title");
      return;
    }
    element.title = new Date(timestamp).toLocaleString();
    const minutes = Math.max(0, Math.floor((Date.now() - timestamp) / 60000));
    const [count, unit] = minutes >= 1440 ? [Math.floor(minutes / 1440), "day"]
      : minutes >= 60 ? [Math.floor(minutes / 60), "hour"] : [minutes, "minute"];
    element.textContent = minutes === 0 ? "Last synced just now"
      : "Last synced " + count + " " + unit + (count === 1 ? "" : "s") + " ago";
  }

  window.initializeCheesyClaimSync = function initializeCheesyClaimSync(form) {
    if (!form || initializedForms.has(form)) return;
    initializedForms.add(form);
    const button = form.querySelector("#sync-cheesy-claims-button");
    const time = form.querySelector("[data-cheesy-time]");
    const error = form.querySelector("[data-cheesy-error]");
    const admin = form.dataset.section !== "claim";
    let state = null;
    let busy = false;

    function setBusy(value) {
      busy = value;
      if (!button) return;
      button.disabled = value;
      button.querySelector(".sync-cheesy-label").textContent = value ? "Syncing..." : "Sync Cheesy Claims";
      button.querySelector(".refresh-spinner").style.display = value ? "inline-block" : "none";
    }

    async function synchronize(manual) {
      if (busy) return;
      busy = true;
      if (button) button.disabled = true;
      if (manual) setBusy(true);
      if (error) error.textContent = "";
      try {
        if (manual) await readStatus(form.action, form);
        if (!button) {
          await readStatus(form.dataset.statusUrl, form);
          return;
        }
        let current = await readStatus(form.dataset.statusUrl, admin && !manual ? form : null);
        const refresh = manual || current.submitted || current.request_pending;
        const deadline = Date.now() + 120000;
        while (current.request_pending) {
          state = current;
          renderTime(time, state);
          setBusy(true);
          if (Date.now() >= deadline) {
            error.textContent = "Sync still pending. Check again later.";
            return;
          }
          await new Promise(resolve => window.setTimeout(resolve, pollDelay));
          current = await readStatus(form.dataset.statusUrl);
        }
        state = current;
        renderTime(time, state);
        if (state.failed) {
          error.textContent = "Last sync failed";
        } else if (refresh) {
          try {
            await refreshResults();
          } catch {
            error.textContent = "Synced. Reload to see updated results.";
          }
        }
      } catch {
        if (time && !state) time.textContent = "Last sync unknown";
        if (error) error.textContent = "Could not verify sync. Please try again.";
      } finally {
        setBusy(false);
      }
    }

    if (button) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        synchronize(true);
      });
      window.setInterval(() => {
        if (state) renderTime(time, state);
      }, 60000);
    }
    synchronize(false);
  };

  window.initializeCheesyClaimSync(document.getElementById("sync-cheesy-claims-form"));
})();
