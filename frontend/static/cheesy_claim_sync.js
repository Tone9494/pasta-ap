(function () {
  const initializedForms = new WeakSet();

  window.initializeCheesyClaimSync = function initializeCheesyClaimSync(form) {
    if (!form || initializedForms.has(form)) return;
    const button = form.querySelector("#sync-cheesy-claims-button");
    if (!button) return;
    initializedForms.add(form);

    const label = button.querySelector(".sync-cheesy-label");
    const spinner = button.querySelector(".refresh-spinner");
    let pollIntervalId = null;

    function setSyncState(inProgress) {
      button.disabled = inProgress;
      button.style.opacity = inProgress ? "0.8" : "1";
      button.style.cursor = inProgress ? "not-allowed" : "pointer";
      if (label) label.textContent = inProgress ? "Syncing..." : "Sync Cheesy Claims";
      if (spinner) spinner.style.display = inProgress ? "inline-block" : "none";
    }

    function stopPolling() {
      if (pollIntervalId === null) return;
      window.clearInterval(pollIntervalId);
      pollIntervalId = null;
    }

    function pollStatus() {
      const statusUrl = String(form.dataset.statusUrl || "").trim();
      if (!statusUrl) return;
      fetch(statusUrl, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: { "Accept": "application/json" },
      })
        .then((response) => {
          if (!response.ok) return null;
          return response.json();
        })
        .then((payload) => {
          if (!payload || payload.ok !== true) return;
          if (payload.request_pending) return;
          stopPolling();
          window.location.reload();
        })
        .catch(function () {
          // Keep polling; transient network issues should not break sync feedback.
        });
    }

    function startPolling() {
      if (pollIntervalId !== null) return;
      setSyncState(true);
      pollStatus();
      pollIntervalId = window.setInterval(pollStatus, 1500);
    }

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (button.disabled) return;
      setSyncState(true);
      fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        credentials: "same-origin",
        cache: "no-store",
      })
        .then(function () {
          startPolling();
        })
        .catch(function () {
          startPolling();
        });
    });
  };
})();
