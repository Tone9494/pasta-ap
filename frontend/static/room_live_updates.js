(function () {
  "use strict";

  window.initializeRoomSphereRange = function () {
    const minInput = document.getElementById("sphere-min-input");
    const maxInput = document.getElementById("sphere-max-input");
    if (!minInput || !maxInput) return null;
    if (minInput.roomSphereController) return minInput.roomSphereController;
    const form = minInput.form;
    const number = (value, fallback) => /^\d+$/.test(String(value)) ? Number(value) : fallback;
    const clamp = (value) => Math.max(1, Math.min(Number(maxInput.max) || 1, value));
    let lastMin = clamp(number(minInput.value, 1));
    let lastMax = clamp(number(maxInput.value, Number(maxInput.max) || 1));
    const container = minInput.closest(".sphere-range-inline");

    function markCurrentSphere(current) {
      const track = container.querySelector(".range-track");
      if (!track) return;
      const bound = Number(maxInput.max);
      const label = container.querySelector(".range-wrap > span");
      track.querySelector(".range-current-sphere")?.remove();
      label.textContent = "Sphere Range";
      if (!current || current >= bound) return;
      label.textContent = "Current Sphere " + current;
      const marker = document.createElement("span");
      marker.className = "range-current-sphere";
      const fraction = (current - 1) / (bound - 1);
      const thumbSize = parseFloat(getComputedStyle(track).getPropertyValue("--slider-thumb-size")) + 2;
      marker.style.left = "calc(" + (fraction * 100) + "% + " + ((0.5 - fraction) * thumbSize - 1) + "px)";
      track.append(marker);
    }

    function syncRanges() {
      const low = document.getElementById("sphere-min-range");
      const high = document.getElementById("sphere-max-range");
      if (low) low.value = String(clamp(number(minInput.value, lastMin)));
      if (high) high.value = String(clamp(number(maxInput.value, lastMax)));
    }

    function normalize(source, announce) {
      let low = clamp(number(minInput.value, lastMin));
      let high = clamp(number(maxInput.value, lastMax));
      if (low > high) {
        if (source === "min") high = low;
        else low = high;
      }
      minInput.value = String(lastMin = low);
      maxInput.value = String(lastMax = high);
      syncRanges();
      if (announce) form.dispatchEvent(new Event("change", { bubbles: true }));
    }

    [minInput, maxInput].forEach(function (input) {
      input.addEventListener("blur", () => normalize(input === minInput ? "min" : "max", true));
      input.addEventListener("keydown", function (event) {
        if (event.key === "Enter" && !event.isComposing) normalize(input === minInput ? "min" : "max", true);
      });
    });
    function commitActive() {
      normalize(document.activeElement === minInput ? "min" : document.activeElement === maxInput ? "max" : "", true);
    }
    form.addEventListener("click", function (event) {
      if (event.target.closest("button[type='submit']")) commitActive();
    }, true);
    form.addEventListener("submit", commitActive);
    form.addEventListener("input", function (event) {
      if (event.target.id === "sphere-min-range") {
        minInput.value = event.target.value;
        normalize("min", false);
      } else if (event.target.id === "sphere-max-range") {
        maxInput.value = event.target.value;
        normalize("max", false);
      }
    });
    form.addEventListener("pointerdown", function (event) {
      if (!event.target.matches(".range-track input")) return;
      form.querySelectorAll(".range-track input").forEach(input => input.classList.toggle("active", input === event.target));
    });
    document.addEventListener("pointerup", function () {
      form.querySelectorAll(".range-track input").forEach(input => input.classList.remove("active"));
    });
    normalize("", false);
    markCurrentSphere(Number(container.dataset.currentSphere));
    const controller = {
      update: function (bound, low, high, preserveInput, current) {
        bound = Math.max(1, Number(bound) || 1);
        minInput.max = maxInput.max = String(bound);
        let wrap = container.querySelector(".range-wrap");
        if (bound > 1 && !wrap) {
          wrap = document.createElement("div");
          wrap.className = "range-wrap";
          wrap.innerHTML = '<span style="display:block;color:#e2e8f0;font-size:0.85rem;margin-bottom:4px;">Sphere Range</span>' +
            '<div class="range-track"><input id="sphere-min-range" type="range" min="1"><input id="sphere-max-range" type="range" min="1"></div>';
          container.insertBefore(wrap, maxInput.parentElement);
        } else if (bound <= 1 && wrap) {
          wrap.remove();
          wrap = null;
        }
        if (wrap) wrap.querySelectorAll("input").forEach(input => { input.max = String(bound); });
        markCurrentSphere(current);
        if (!preserveInput) {
          minInput.value = String(low || 1);
          maxInput.value = String(high || bound);
          normalize("", false);
        } else syncRanges();
      },
    };
    minInput.roomSphereController = controller;
    return controller;
  };

  window.createRoomLiveUpdates = function (config, formatTime) {
    const button = document.getElementById("trigger-room-refresh");
    const form = document.querySelector("form.open-toolbar, form.collected-toolbar");
    const scroller = document.querySelector(".room-table-scroll");
    const ranges = window.initializeRoomSphereRange();
    const cleanUrl = new URL(window.location.href);
    if (cleanUrl.searchParams.has("refresh")) {
      cleanUrl.searchParams.delete("refresh");
      window.history.replaceState(window.history.state, "", cleanUrl.toString());
    }
    const normalDelay = 60000;
    let revision = String(config.revision);
    let contextKey = config.context_key;
    let timer = null;
    let controller = null;
    let running = false;
    let queued = false;
    let stopped = false;
    let suspended = false;
    let generation = 0;
    let mutations = 0;
    let forceData = false;
    let manualRequested = false;
    let pending = button.dataset.refreshPending === "1";
    let failures = 0;
    const serializeForm = () => JSON.stringify(Array.from(new FormData(form).entries()));
    let appliedFormKey = serializeForm();
    const dirty = () => serializeForm() !== appliedFormKey;
    scroller.style.overflowAnchor = "none";

    function setRefreshUi(active) {
      button.disabled = active;
      button.style.opacity = active ? "0.8" : "1";
      button.style.cursor = active ? "not-allowed" : "pointer";
      button.querySelector(".refresh-label").textContent = active ? "Refreshing..." : "Refresh";
      button.querySelector(".refresh-spinner").style.display = active ? "inline-block" : "none";
    }

    function clearTimer() {
      if (timer !== null) window.clearTimeout(timer);
      timer = null;
    }

    function schedule(delay) {
      clearTimer();
      if (!stopped && !suspended && !document.hidden && !mutations) timer = window.setTimeout(poll, delay);
    }

    function invalidate() {
      generation += 1;
      if (controller) controller.abort();
    }

    function requestCheck(force) {
      forceData = forceData || !!force;
      if (running) queued = true;
      else schedule(0);
    }

    function navigate(url) {
      stopped = true;
      clearTimer();
      const target = new URL(url || window.location.href, window.location.href);
      target.searchParams.delete("refresh");
      window.location.assign(target.origin === window.location.origin ? target.toString() : window.location.pathname);
    }

    async function fetchJson(url, options, signal) {
      const response = await fetch(url, Object.assign({ credentials: "same-origin", cache: "no-store", signal: signal }, options));
      if (response.redirected) {
        navigate(response.url);
        return null;
      }
      if (response.status === 403 || response.status === 404) {
        navigate();
        return null;
      }
      if (response.status === 400) {
        const error = await response.json().catch(() => null);
        if (error && error.reload_required) { navigate(); return null; }
      }
      if (!response.ok) throw new Error("room-request-failed");
      const payload = await response.json();
      if (!payload || payload.ok !== true) throw new Error("room-response-invalid");
      return payload;
    }

    function replaceRegion(id, html) {
      const element = document.getElementById(id);
      const candidate = document.createElement("div");
      candidate.innerHTML = html;
      if (!element.isEqualNode(Object.assign(candidate, { id: id }))) element.innerHTML = html;
    }

    function updateOpenCounts(showLogic) {
      const counts = document.querySelector(".open-check-counts");
      if (!counts) return;
      const body = document.getElementById("room-open-rows");
      const logic = counts.querySelector("[data-logic-count-group]");
      if (showLogic !== undefined) logic.hidden = !showLogic;
      counts.querySelector("[data-open-count]").textContent = body.querySelectorAll("tr[data-row-id]").length;
      logic.querySelector("[data-logic-count]").textContent = logic.hidden
        ? "" : body.querySelectorAll('.logic-dot[role="img"]').length;
    }

    function updateRows(html, headHtml) {
      const body = document.getElementById("room-open-rows");
      const incoming = document.createElement("tbody");
      incoming.innerHTML = html;
      const nextRows = Array.from(incoming.children);
      const ids = new Set(nextRows.map(row => row.dataset.rowId).filter(Boolean));
      const oldRows = Array.from(body.children);
      const top = scroller.getBoundingClientRect().top + scroller.querySelector("thead").getBoundingClientRect().height;
      const index = oldRows.findIndex(row => row.getBoundingClientRect().bottom > top);
      const ordered = oldRows.slice(Math.max(index, 0)).concat(oldRows.slice(0, Math.max(index, 0)).reverse());
      const anchor = ordered.find(row => ids.has(row.dataset.rowId));
      const anchorTop = anchor ? anchor.getBoundingClientRect().top : null;
      const anchorId = anchor ? anchor.dataset.rowId : null;
      const oldTop = scroller.scrollTop;
      const oldLeft = scroller.scrollLeft;
      const oldWindowX = window.scrollX;
      const oldWindowY = window.scrollY;
      const existing = new Map(oldRows.filter(row => row.dataset.rowId).map(row => [row.dataset.rowId, row]));
      oldRows.forEach(row => { if (!ids.has(row.dataset.rowId)) row.remove(); });
      nextRows.forEach(function (candidate, position) {
        let row = existing.get(candidate.dataset.rowId);
        if (!row || !row.isEqualNode(candidate)) {
          if (row && row.isConnected) row.replaceWith(candidate);
          row = candidate;
        }
        if (body.children[position] !== row) body.insertBefore(row, body.children[position] || null);
      });
      const head = scroller.querySelector("thead");
      const nextHead = document.createElement("thead");
      nextHead.innerHTML = headHtml;
      if (!head.isEqualNode(nextHead)) head.replaceChildren(...nextHead.childNodes);
      const nextAnchor = anchorId ? Array.from(body.children).find(row => row.dataset.rowId === anchorId) : null;
      if (nextAnchor) scroller.scrollTop += nextAnchor.getBoundingClientRect().top - anchorTop;
      else scroller.scrollTop = oldTop;
      scroller.scrollLeft = oldLeft;
      window.scrollTo(oldWindowX, oldWindowY);
    }

    function updateFilterOptions(payload, preserveInput) {
      const choices = payload.filter_options || {};
      const panel = form.querySelector("#finder-slots");
      const mine = new Set(payload.claimed_slots || []);
      const selected = new Set(config.filters.live_finders);
      const current = new Map(Array.from(panel.querySelectorAll("input[name='filter_finder']")).map(input => [input.value, input]));
      (choices.finders || []).forEach(function (name) {
        if (current.has(name)) return;
        const label = document.createElement("label");
        label.className = "finder-option";
        const input = document.createElement("input");
        input.type = "checkbox";
        input.name = "filter_finder";
        input.value = name;
        input.checked = !preserveInput && (config.filters.live_all_finders || selected.has(name));
        label.append(input, document.createTextNode(" " + name));
        panel.append(label);
      });
      panel.querySelectorAll("input[name='filter_finder']").forEach(function (input) {
        input.dataset.isMine = mine.has(input.value) ? "1" : "0";
      });
      const sort = form.querySelector("select[name='sort_by']");
      (payload.sort_by_options || []).forEach(function (option) {
        if (!Array.from(sort.options).some(currentOption => currentOption.value === option[0])) sort.add(new Option(option[1], option[0]));
      });
      let progression = form.querySelector(".progression-popout");
      if (!progression && payload.show_progression_filter && payload.progression_filter_html) {
        const fragment = document.createElement("div");
        fragment.innerHTML = payload.progression_filter_html;
        form.insertBefore(fragment.firstElementChild, form.querySelector(".sphere-range-inline"));
        progression = form.querySelector(".progression-popout");
      }
      if (progression) progression.parentElement.style.display = payload.show_progression_filter ? "" : "none";
      if (config.view === "user_all") {
        let toggle = form.querySelector(".logic-toggle");
        if (!payload.show_logic) {
          toggle?.remove();
        } else if (!toggle) {
          toggle = document.createElement("label");
          toggle.className = "logic-toggle";
          const checkbox = document.createElement("input");
          checkbox.type = "checkbox";
          checkbox.name = "filter_logic";
          checkbox.value = "in";
          checkbox.checked = payload.filter_logic === "in";
          toggle.append(checkbox, document.createTextNode(" In Logic Only"));
          form.querySelector(".quick-slot-filter[data-slot-filter='all']").after(toggle);
        }
        config.filters.filter_logic = payload.filter_logic;
      }
      if (ranges) ranges.update(payload.sphere_max_bound, payload.sphere_min, payload.sphere_max, preserveInput, payload.current_sphere);
    }

    function apply(payload) {
      const fragments = payload.fragments;
      if (!fragments || ["head", "rows", "summary", "heading", "limit"].some(key => typeof fragments[key] !== "string")) {
        throw new Error("room-fragments-invalid");
      }
      const preserveInput = dirty() || form.contains(document.activeElement);
      replaceRegion("room-heading", fragments.heading);
      replaceRegion("room-summary-region", fragments.summary);
      replaceRegion("room-limit-region", fragments.limit);
      updateFilterOptions(payload, preserveInput);
      updateRows(fragments.rows, fragments.head);
      updateOpenCounts(payload.show_logic);
      document.dispatchEvent(new CustomEvent("room-live-updated", {
        detail: { preserveInput, slotGroups: payload.slot_groups },
      }));
      if (!preserveInput) appliedFormKey = serializeForm();
    }

    async function poll() {
      timer = null;
      if (running || stopped || suspended || document.hidden || mutations) return;
      running = true;
      queued = false;
      const epoch = generation;
      controller = new AbortController();
      const activeController = controller;
      const timeout = window.setTimeout(() => activeController.abort(), 30000);
      let delay = normalDelay;
      try {
        if (manualRequested) {
          const csrf = form.querySelector("input[name='csrf_token']").value;
          const requested = await fetchJson(config.refresh_url, { method: "POST", headers: { "X-CSRF-Token": csrf } }, controller.signal);
          if (!requested || epoch !== generation) return;
          manualRequested = false;
          pending = true;
        }
        const statusUrl = new URL(config.status_url, window.location.href);
        statusUrl.searchParams.set("view", config.view);
        const status = await fetchJson(statusUrl.toString(), {}, controller.signal);
        if (!status || epoch !== generation) return;
        if (typeof status.request_pending !== "boolean" || typeof status.view_revision !== "string" || typeof status.context_key !== "string") {
          throw new Error("room-status-invalid");
        }
        pending = status.request_pending;
        setRefreshUi(pending);
        const label = document.getElementById("last-room-update-label");
        label.dataset.utc = status.last_update_iso || "";
        label.textContent = formatTime(label.dataset.utc);
        if (forceData || revision !== status.view_revision || contextKey !== status.context_key) {
          if (document.querySelector('[id$="modal"][aria-hidden="false"]')) {
            delay = 1500;
            return;
          }
          const payload = await fetchJson(config.data_url, {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-CSRF-Token": form.querySelector("input[name='csrf_token']").value },
            body: JSON.stringify({ view: config.view, filters: config.filters }),
          }, controller.signal);
          if (!payload || epoch !== generation || mutations || document.hidden) return;
          if (document.querySelector('[id$="modal"][aria-hidden="false"]')) { delay = 1500; return; }
          apply(payload);
          revision = String(payload.view_revision);
          contextKey = payload.context_key;
          forceData = false;
        }
        failures = 0;
        delay = pending ? 1500 : normalDelay;
      } catch (_error) {
        if (epoch === generation) {
          failures = Math.min(failures + 1, 8);
          delay = Math.min((pending || manualRequested ? 1500 : normalDelay) * Math.pow(2, failures), pending || manualRequested ? 30000 : 300000);
          if (manualRequested) setRefreshUi(false);
        }
      } finally {
        window.clearTimeout(timeout);
        controller = null;
        running = false;
        schedule(queued ? 0 : delay);
      }
    }

    button.addEventListener("click", function () {
      if (pending || manualRequested) return;
      manualRequested = true;
      forceData = true;
      setRefreshUi(true);
      invalidate();
      requestCheck(false);
    });
    form.addEventListener("submit", function () {
      suspended = true;
      clearTimer();
      invalidate();
    });
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) { clearTimer(); invalidate(); }
      else requestCheck(false);
    });
    window.addEventListener("pagehide", function () { suspended = true; clearTimer(); invalidate(); });
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) { suspended = false; requestCheck(false); }
    });
    setRefreshUi(pending);
    schedule(pending ? 0 : normalDelay);
    return {
      isFilterDirty: dirty,
      check: requestCheck,
      beginMutation: function () {
        mutations += 1;
        invalidate();
        clearTimer();
        let finished = false;
        return function () {
          if (finished) return;
          finished = true;
          mutations -= 1;
          updateOpenCounts();
          requestCheck(true);
        };
      },
      destroy: function () { stopped = true; clearTimer(); invalidate(); },
    };
  };
})();
