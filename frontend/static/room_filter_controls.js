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

    const slots = filterForm.querySelector("#finder-slots");
    const users = filterForm.querySelector("#finder-users");
    const modes = filterForm.querySelectorAll(".finder-modes button");
    const finderSearch = filterForm.querySelector(".finder-search");
    const finderPopout = finderSearch.closest(".finder-popout");
    const list = filterForm.querySelector(".finder-list");
    const all = filterForm.querySelector("#filter-finder-all");
    const mine = filterForm.querySelector("#filter-finder-mine");
    const selections = new Map();
    let renderedGroups;

    function filterFinderOptions() {
      const searchText = finderSearch.value.toLowerCase();
      if (!slots.hidden) {
        for (const input of selections.get(all)) {
          input.closest(".finder-option").hidden = !input.value.toLowerCase().includes(searchText);
        }
      } else {
        for (const row of users.children) {
          row.hidden = !row.dataset.name.toLowerCase().includes(searchText);
        }
      }
    }

    function resetSearch() {
      finderSearch.value = "";
      list.scrollTop = 0;
      filterFinderOptions();
    }

    modes.forEach(button => {
      button.addEventListener("click", () => {
        const showUsers = button.getAttribute("aria-controls") === users.id;
        if (showUsers === slots.hidden) return;
        slots.hidden = showUsers;
        users.hidden = !showUsers;
        modes.forEach(mode => mode.setAttribute("aria-pressed", String(mode === button)));
        const label = showUsers ? "Search users" : "Search slots";
        finderSearch.placeholder = label + "...";
        finderSearch.setAttribute("aria-label", label);
        resetSearch();
      });
    });
    finderSearch.addEventListener("input", () => {
      list.scrollTop = 0;
      filterFinderOptions();
    });
    finderSearch.addEventListener("keydown", function (event) {
      if (event.key === "Enter" && !event.isComposing) event.preventDefault();
    });
    finderPopout.addEventListener("toggle", function () {
      if (!finderPopout.open) resetSearch();
      else if (!window.matchMedia("(pointer: coarse)").matches) finderSearch.focus();
    });

    function renderUsers(groups) {
      const rows = document.createDocumentFragment();
      for (const group of groups) {
        const row = document.createElement("label");
        row.className = "finder-option";
        row.dataset.name = group.name ?? "Unclaimed";
        const input = document.createElement("input");
        input.type = "checkbox";
        const count = document.createElement("span");
        count.className = "finder-user-count";
        count.textContent = group.slots.length;
        row.append(input, document.createTextNode(row.dataset.name), count);
        rows.append(row);
      }
      users.replaceChildren(rows);
    }

    // Only the individual slot checkboxes carry the selected names into the form.
    function rebuildSelections(groups) {
      const inputs = Array.from(slots.querySelectorAll("input[name='filter_finder']"));
      selections.clear();
      selections.set(all, inputs);
      selections.set(mine, inputs.filter(input => input.dataset.isMine === "1"));
      if (!users) return;
      if (groups && JSON.stringify(groups) !== JSON.stringify(renderedGroups)) {
        renderUsers(groups);
        renderedGroups = groups;
      }
      const byName = new Map(inputs.map(input => [input.value, input]));
      renderedGroups.forEach((group, index) => {
        const checkbox = users.children[index].querySelector("input");
        selections.set(checkbox, group.slots.map(name => byName.get(name)).filter(Boolean));
      });
    }

    function syncSelections() {
      for (const [checkbox, inputs] of selections) {
        const count = inputs.reduce((sum, input) => sum + Number(input.checked), 0);
        checkbox.disabled = inputs.length === 0;
        checkbox.checked = count > 0 && count === inputs.length;
        checkbox.indeterminate = count > 0 && count < inputs.length;
        if (checkbox === all) {
          finderPopout.querySelector("summary").textContent = count ? "Select Slots (" + count + ")" : "Select Slots";
        }
      }
    }

    function setQuickSelection(onlyMine) {
      for (const input of selections.get(all)) {
        input.checked = !onlyMine || input.dataset.isMine === "1";
      }
      syncSelections();
    }

    finderPopout.addEventListener("change", event => {
      const group = selections.get(event.target);
      if (group) {
        for (const input of group) input.checked = event.target.checked;
      }
      if (group || event.target.name === "filter_finder") syncSelections();
    });

    document.addEventListener("room-live-updated", function (event) {
      rebuildSelections(event.detail?.slotGroups);
      filterFinderOptions();
      syncSelections();
      if (event.detail && !event.detail.preserveInput) {
        appliedFilterStateKey = serializeFilterState();
        syncApplyButtonDirtyState();
      }
    });

    rebuildSelections(users ? JSON.parse(users.dataset.groups) : []);
    syncSelections();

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
          setQuickSelection(true);
        } else if (mode === "all") {
          setQuickSelection(false);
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
