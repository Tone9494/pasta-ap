(function () {
  const initializedWarnings = new WeakSet();

  window.initializeRoomSummaryWarning = function initializeRoomSummaryWarning(warning) {
    if (!warning || initializedWarnings.has(warning)) return;
    initializedWarnings.add(warning);

    const dismissButton = document.querySelector("[data-summary-warning-dismiss]");
    const storageKey = "pasta.summaryWarningDismissedUntil";
    const narrowQuery = window.matchMedia("(max-width: 1600px)");
    const dismissMs = 7 * 24 * 60 * 60 * 1000;
    let wasNarrow = narrowQuery.matches;

    function migrateDismissedUntil() {
      try {
        const previousStorageKey = "spheretracker.summaryWarningDismissedUntil";
        if (window.localStorage.getItem(storageKey) === null) {
          const dismissedUntil = window.localStorage.getItem(previousStorageKey);
          if (dismissedUntil !== null) {
            window.localStorage.setItem(storageKey, dismissedUntil);
          }
        }
        window.localStorage.removeItem(previousStorageKey);
      } catch (error) {
        return;
      }
    }

    function getDismissedUntil() {
      try {
        return Number(window.localStorage.getItem(storageKey) || "0");
      } catch (error) {
        return 0;
      }
    }

    function setDismissedUntil(value) {
      try {
        window.localStorage.setItem(storageKey, String(value));
      } catch (error) {
        return;
      }
    }

    function clearDismissedUntil() {
      try {
        window.localStorage.removeItem(storageKey);
      } catch (error) {
        return;
      }
    }

    function syncWarningVisibility() {
      if (!warning) return;
      const dismissedUntil = getDismissedUntil();
      warning.classList.toggle("is-dismissed", narrowQuery.matches && dismissedUntil > Date.now());
    }

    if (dismissButton) {
      dismissButton.addEventListener("click", function () {
        setDismissedUntil(Date.now() + dismissMs);
        syncWarningVisibility();
      });
    }

    function handleViewportChange() {
      const isNarrow = narrowQuery.matches;
      if (!wasNarrow && isNarrow) {
        clearDismissedUntil();
      }
      wasNarrow = isNarrow;
      syncWarningVisibility();
    }

    migrateDismissedUntil();
    syncWarningVisibility();
    if (typeof narrowQuery.addEventListener === "function") {
      narrowQuery.addEventListener("change", handleViewportChange);
    } else if (typeof narrowQuery.addListener === "function") {
      narrowQuery.addListener(handleViewportChange);
    }
  };
})();
