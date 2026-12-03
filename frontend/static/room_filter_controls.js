(function () {
  const initializedForms = new WeakSet();

  window.initializeRoomFilterControls = function initializeRoomFilterControls(filterForm) {
    if (!filterForm || initializedForms.has(filterForm)) return;
    initializedForms.add(filterForm);

    const finderPopouts = Array.from(document.querySelectorAll(".finder-popout"));
    if (finderPopouts.length > 0) {
      document.addEventListener("click", function (event) {
        const target = event.target;
        for (const popout of finderPopouts) {
          if (!popout.contains(target)) {
            popout.removeAttribute("open");
          }
        }
      });

      document.addEventListener("keydown", function (event) {
        if (event.key !== "Escape") return;
        for (const popout of finderPopouts) {
          popout.removeAttribute("open");
        }
      });
    }

    const mineFinderCheckbox = document.getElementById("filter-finder-mine");
    const allFinderCheckbox = document.getElementById("filter-finder-all");
    let finderCheckboxes = Array.from(
      document.querySelectorAll(".finder-panel input[type='checkbox'][name='filter_finder']")
    );
    let mineSlotCheckboxes = finderCheckboxes.filter(
      (finderCheckbox) => finderCheckbox.dataset.isMine === "1"
    );
    const finderSearch = filterForm.querySelector(".finder-search");

    function filterFinderOptions() {
      const searchText = finderSearch ? finderSearch.value.toLowerCase() : "";
      finderCheckboxes.forEach((finderCheckbox) => {
        finderCheckbox.closest(".finder-option").hidden = !finderCheckbox.value.toLowerCase().includes(searchText);
      });
    }

    if (finderSearch) {
      const finderPopout = finderSearch.closest(".finder-popout");
      finderSearch.addEventListener("input", filterFinderOptions);
      finderSearch.addEventListener("keydown", function (event) {
        if (event.key === "Enter" && !event.isComposing) event.preventDefault();
      });
      finderPopout.addEventListener("toggle", function () {
        if (finderPopout.open) {
          finderSearch.focus();
        } else {
          finderSearch.value = "";
          filterFinderOptions();
        }
      });
    }

    function setAllSlotFilterSelection() {
      finderCheckboxes.forEach((finderCheckbox) => {
        finderCheckbox.checked = true;
      });
      if (mineFinderCheckbox) {
        mineFinderCheckbox.checked = false;
        mineFinderCheckbox.indeterminate = false;
      }
      syncAllFinderCheckboxState();
      syncMineFinderCheckboxState();
    }

    function setMineSlotFilterSelection() {
      finderCheckboxes.forEach((finderCheckbox) => {
        finderCheckbox.checked = finderCheckbox.dataset.isMine === "1";
      });
      if (mineFinderCheckbox) {
        mineFinderCheckbox.checked = mineSlotCheckboxes.length > 0;
        mineFinderCheckbox.indeterminate = false;
      }
      syncAllFinderCheckboxState();
      syncMineFinderCheckboxState();
    }

    function syncAllFinderCheckboxState() {
      if (!allFinderCheckbox) return;
      if (finderCheckboxes.length === 0) {
        allFinderCheckbox.checked = false;
        allFinderCheckbox.indeterminate = false;
        allFinderCheckbox.disabled = true;
        return;
      }
      const checkedCount = finderCheckboxes.filter((finderCheckbox) => finderCheckbox.checked).length;
      allFinderCheckbox.disabled = false;
      allFinderCheckbox.checked = checkedCount === finderCheckboxes.length;
      allFinderCheckbox.indeterminate = checkedCount > 0 && checkedCount < finderCheckboxes.length;
    }

    function syncMineFinderCheckboxState() {
      if (!mineFinderCheckbox) return;
      if (mineSlotCheckboxes.length === 0) {
        mineFinderCheckbox.checked = false;
        mineFinderCheckbox.indeterminate = false;
        mineFinderCheckbox.disabled = true;
        return;
      }
      const checkedCount = mineSlotCheckboxes.filter((finderCheckbox) => finderCheckbox.checked).length;
      mineFinderCheckbox.disabled = false;
      mineFinderCheckbox.checked = checkedCount === mineSlotCheckboxes.length;
      mineFinderCheckbox.indeterminate = checkedCount > 0 && checkedCount < mineSlotCheckboxes.length;
    }

    if (allFinderCheckbox) {
      allFinderCheckbox.addEventListener("change", function () {
        const nextChecked = allFinderCheckbox.checked;
        finderCheckboxes.forEach((finderCheckbox) => {
          finderCheckbox.checked = nextChecked;
        });
        allFinderCheckbox.indeterminate = false;
        syncMineFinderCheckboxState();
      });
    }

    document.addEventListener("change", function (event) {
      if (!event.target.matches("input[name='filter_finder']")) return;
      syncAllFinderCheckboxState();
      syncMineFinderCheckboxState();
    });
    document.addEventListener("room-live-updated", function (event) {
      finderCheckboxes = Array.from(document.querySelectorAll("input[name='filter_finder'][type='checkbox']"));
      mineSlotCheckboxes = finderCheckboxes.filter(function (input) { return input.dataset.isMine === "1"; });
      filterFinderOptions();
      syncAllFinderCheckboxState();
      syncMineFinderCheckboxState();
      if (event.detail && !event.detail.preserveInput) {
        appliedFilterStateKey = serializeFilterState();
        syncApplyButtonDirtyState();
      }
    });

    if (mineFinderCheckbox) {
      mineFinderCheckbox.addEventListener("change", function () {
        const nextChecked = mineFinderCheckbox.checked;
        mineSlotCheckboxes.forEach((finderCheckbox) => {
          finderCheckbox.checked = nextChecked;
        });
        mineFinderCheckbox.indeterminate = false;
        syncAllFinderCheckboxState();
        syncMineFinderCheckboxState();
      });
    }

    syncAllFinderCheckboxState();
    syncMineFinderCheckboxState();

    if (window.initializeRoomSphereRange) window.initializeRoomSphereRange();

    const applyFilterButton = filterForm
      ? filterForm.querySelector("button[name='filter_action'][value='apply']")
      : null;
    const quickSlotFilterButtons = filterForm
      ? Array.from(filterForm.querySelectorAll(".quick-slot-filter"))
      : [];
    let appliedFilterStateKey = "";

    function serializeFilterState() {
      if (!filterForm) return "";
      const formData = new FormData(filterForm);
      const entries = [];
      for (const [key, value] of formData.entries()) {
        if (key === "csrf_token" || key === "filter_action") continue;
        entries.push(key + "=" + String(value));
      }
      entries.sort();
      return entries.join("&");
    }

    function setApplyButtonDirtyState(isDirty) {
      if (!applyFilterButton) return;
      applyFilterButton.classList.toggle("apply-dirty", Boolean(isDirty));
    }

    function syncApplyButtonDirtyState() {
      if (!applyFilterButton) return;
      setApplyButtonDirtyState(serializeFilterState() !== appliedFilterStateKey);
    }

    if (filterForm && applyFilterButton) {
      appliedFilterStateKey = serializeFilterState();
      filterForm.addEventListener("input", syncApplyButtonDirtyState);
      filterForm.addEventListener("change", syncApplyButtonDirtyState);
      filterForm.addEventListener("submit", function (event) {
        const submitter = event.submitter;
        if (!submitter || submitter.name !== "filter_action") return;
        if (submitter.value === "apply" || submitter.value === "clear") {
          setApplyButtonDirtyState(false);
        }
      });
    }

    quickSlotFilterButtons.forEach(function (button) {
      button.addEventListener("click", function () {
        const mode = String(button.dataset.slotFilter || "").trim();
        if (mode === "mine") {
          setMineSlotFilterSelection();
        } else if (mode === "all") {
          setAllSlotFilterSelection();
        } else {
          return;
        }
        if (applyFilterButton) {
          applyFilterButton.click();
        } else if (filterForm) {
          filterForm.submit();
        }
      });
    });
  };
})();
