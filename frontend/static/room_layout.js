(function () {
  const shell = document.querySelector(".room-shell");
  const card = shell.querySelector(".room-card");
  const summary = document.getElementById("room-summary-region");
  const summaryToggle = document.getElementById("summary-toggle");
  const filters = document.getElementById("room-filters");
  const filtersToggle = document.getElementById("filters-toggle");
  let openPanel = null;

  function layout() {
    const available = !!summary.querySelector(".room-summary");
    const styles = getComputedStyle(card);
    // Measure the full shell so the sidebar cannot change its own breakpoint.
    const width = name => parseFloat(styles.getPropertyValue(name));
    const innerWidth = shell.clientWidth - (card.offsetWidth - card.clientWidth)
      - parseFloat(styles.paddingLeft) - parseFloat(styles.paddingRight);
    const columns = card.querySelector(".room-table thead tr").cells.length;
    const listWidth = Math.max(width("--list-width"), columns * 150);
    const wide = innerWidth >= listWidth + width("--summary-width") + width("--room-gap");
    const beside = available && wide;
    card.classList.toggle("cards", innerWidth < Math.max(570, columns * 140));

    if (wide || (!available && openPanel === summary)) openPanel = null;
    const showSummary = beside || openPanel === summary;
    const showFilters = wide || openPanel === filters;

    shell.classList.toggle("with-sidebar", beside);
    if (beside && summary.parentNode !== shell) shell.append(summary);
    if (!beside && summary.parentNode === shell) card.querySelector(".room-tools").after(summary);
    summary.hidden = !showSummary;
    filters.classList.toggle("expanded", showFilters);
    summaryToggle.hidden = wide || !available;
    filtersToggle.hidden = wide;
    summaryToggle.setAttribute("aria-expanded", String(showSummary));
    filtersToggle.setAttribute("aria-expanded", String(showFilters));
  }

  function togglePanel(panel) {
    openPanel = openPanel === panel ? null : panel;
    layout();
  }

  summaryToggle.addEventListener("click", () => togglePanel(summary));
  filtersToggle.addEventListener("click", () => togglePanel(filters));

  function indicateFilters() {
    const slots = filters.querySelector("#filter-finder-all");
    const logic = filters.querySelector("select[name=filter_logic]");
    const match = filters.querySelector("select[name=filter_slot_match]");
    const active = slots?.indeterminate || (logic && logic.value !== "all")
      || (match && match.value !== "both")
      || filters.querySelector("input[name=filter_logic]:checked, input[name=filter_progression]:checked")
      || Array.from(filters.querySelectorAll("input[type=number]")).some(input =>
        input.value && input.value !== (input.name.endsWith("min") ? input.min : input.max));
    filtersToggle.classList.toggle("has-filters", !!active);
    filtersToggle.setAttribute("aria-label", active ? "Filters, active" : "Filters");
  }

  // Finder selection is synchronized by the filter controls on the document.
  document.addEventListener("change", event => {
    if (filters.contains(event.target)) indicateFilters();
  });
  filters.addEventListener("input", indicateFilters);
  filters.addEventListener("click", event => {
    if (event.target.closest(".quick-slot-filter")) indicateFilters();
  });
  document.addEventListener("room-live-updated", () => {
    layout();
    indicateFilters();
  });
  // The shell width follows the viewport. Opening a panel only changes its height.
  window.addEventListener("resize", layout);
  layout();
  indicateFilters();
  window.initializeRoomRefreshAndTime();
})();
