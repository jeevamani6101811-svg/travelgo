/* TravelGo — Interactive Frontend Scripts & REST API Integration */
document.addEventListener("DOMContentLoaded", () => {
  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const csrfToken = csrfMeta ? csrfMeta.getAttribute("content") : "";

  // Helper: Toast notifications
  const showToast = (message, variant = "primary") => {
    let container = document.getElementById("tg-toast-container");
    if (!container) {
      container = document.createElement("div");
      container.id = "tg-toast-container";
      container.className = "toast-container position-fixed bottom-0 end-0 p-3";
      container.style.zIndex = "1085";
      document.body.appendChild(container);
    }
    const toastEl = document.createElement("div");
    toastEl.className = `toast align-items-center text-bg-${variant} border-0 shadow`;
    toastEl.setAttribute("role", "alert");
    toastEl.innerHTML = `
      <div class="d-flex">
        <div class="toast-body small fw-medium">${escapeHtml(message)}</div>
        <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast" aria-label="Close"></button>
      </div>
    `;
    container.appendChild(toastEl);
    if (window.bootstrap && window.bootstrap.Toast) {
      const toast = new bootstrap.Toast(toastEl, { delay: 4000 });
      toastEl.addEventListener("hidden.bs.toast", () => toastEl.remove());
      toast.show();
    } else {
      setTimeout(() => toastEl.remove(), 4000);
    }
  };

  const escapeHtml = (str) =>
    String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  // Helper: API fetch with CSRF token header
  const apiFetch = async (url, options = {}) => {
    const headers = Object.assign(
      { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
      options.headers || {}
    );
    const resp = await fetch(url, Object.assign({}, options, { headers }));
    const data = await resp.json().catch(() => ({ ok: false, error: "Unexpected response from server." }));
    if (!resp.ok || data.ok === false) {
      throw new Error(data.error || `Request failed (${resp.status})`);
    }
    return data;
  };

  // 1. Travel mode switcher on Home search card
  const modeTabs = document.querySelectorAll("[data-travel-mode]");
  const typeInput = document.getElementById("search-travel-type");
  const originGroup = document.getElementById("search-origin-group");
  const originInput = document.getElementById("search-origin");
  const destLabel = document.getElementById("search-dest-label");
  const paxLabel = document.getElementById("search-pax-label");

  if (modeTabs.length && typeInput) {
    const applyMode = (mode) => {
      typeInput.value = mode;
      modeTabs.forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.travelMode === mode);
      });
      if (mode === "hotel") {
        if (originGroup) originGroup.classList.add("d-none");
        if (originInput) originInput.removeAttribute("required");
        if (destLabel) destLabel.textContent = "City / Hotel";
        if (paxLabel) paxLabel.textContent = "Rooms";
      } else {
        if (originGroup) originGroup.classList.remove("d-none");
        if (destLabel) destLabel.textContent = "To";
        if (paxLabel) paxLabel.textContent = "Passengers";
      }
    };

    modeTabs.forEach((tab) => {
      tab.addEventListener("click", () => applyMode(tab.dataset.travelMode));
    });
    applyMode(typeInput.value || "all");
  }

  // 2. Date validation: return date >= departure date
  const depDate = document.querySelector("input[name='departure_date'], input[name='travel_date']");
  const retDate = document.querySelector("input[name='return_date']");
  if (depDate && retDate) {
    const syncDates = () => {
      if (depDate.value) {
        retDate.min = depDate.value;
        if (retDate.value && retDate.value < depDate.value) {
          retDate.value = depDate.value;
        }
      }
    };
    depDate.addEventListener("change", syncDates);
    syncDates();
  }

  // 3. Live fare breakdown on Booking Confirmation page
  const paxInput = document.getElementById("booking-passengers");
  const fareWrapper = document.getElementById("fare-summary");
  if (paxInput && fareWrapper) {
    const unitPrice = parseFloat(fareWrapper.dataset.unitPrice || "0");
    const feePct = parseFloat(fareWrapper.dataset.feePercent || "5");
    const currency = fareWrapper.dataset.currency || "$";
    const subEl = document.getElementById("fare-subtotal");
    const feeEl = document.getElementById("fare-fee");
    const totEl = document.getElementById("fare-total");
    const qtyEl = document.getElementById("fare-qty-label");

    const fmt = (n) =>
      `${currency}${n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

    const recalc = () => {
      const qty = Math.max(1, parseInt(paxInput.value || "1", 10) || 1);
      const sub = Math.round(unitPrice * qty * 100) / 100;
      const fee = Math.round(sub * (feePct / 100) * 100) / 100;
      const total = Math.round((sub + fee) * 100) / 100;
      if (qtyEl) qtyEl.textContent = qty;
      if (subEl) subEl.textContent = fmt(sub);
      if (feeEl) feeEl.textContent = fmt(fee);
      if (totEl) totEl.textContent = fmt(total);
    };
    paxInput.addEventListener("input", recalc);
    paxInput.addEventListener("change", recalc);
    recalc();
  }

  // 4. Populate Cancel Booking modal dynamically
  const cancelModal = document.getElementById("cancelBookingModal");
  if (cancelModal) {
    cancelModal.addEventListener("show.bs.modal", (event) => {
      const button = event.relatedTarget;
      if (!button) return;
      const bookingId = button.getAttribute("data-booking-id");
      const bookingTitle = button.getAttribute("data-booking-title");
      const cancelUrl = button.getAttribute("data-cancel-url");
      const idEl = cancelModal.querySelector("#modal-booking-id");
      const titleEl = cancelModal.querySelector("#modal-booking-title");
      const formEl = cancelModal.querySelector("#cancel-booking-form");
      if (idEl) idEl.textContent = bookingId || "";
      if (titleEl) titleEl.textContent = bookingTitle || "";
      if (formEl && cancelUrl) formEl.setAttribute("action", cancelUrl);
    });
  }

  // 5. Bootstrap client-side form validation
  document.querySelectorAll(".needs-validation").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!form.checkValidity()) {
        event.preventDefault();
        event.stopPropagation();
      }
      form.classList.add("was-validated");
    });
  });

  // 6. Password confirmation live match check
  const pw = document.querySelector("input[name='password'], input[name='new_password']");
  const pwConfirm = document.querySelector("input[name='confirm_password'], input[name='confirm_new_password']");
  if (pw && pwConfirm) {
    const checkMatch = () => {
      if (pwConfirm.value && pw.value !== pwConfirm.value) {
        pwConfirm.setCustomValidity("Passwords do not match.");
      } else {
        pwConfirm.setCustomValidity("");
      }
    };
    pw.addEventListener("input", checkMatch);
    pwConfirm.addEventListener("input", checkMatch);
  }

  // 7. Live SNS Notification Center modal backed by GET /api/notifications
  const notifModal = document.getElementById("notificationsModal");
  if (notifModal) {
    const listEl = document.getElementById("notifications-list");
    const modeLabelEl = document.getElementById("notifications-mode-label");
    const loadNotifications = async () => {
      if (!listEl) return;
      listEl.innerHTML = `<div class="text-center py-4 text-muted"><span class="spinner-border spinner-border-sm me-2"></span>Loading notifications...</div>`;
      try {
        const data = await apiFetch("/api/notifications", { method: "GET" });
        if (modeLabelEl) {
          modeLabelEl.textContent =
            data.mode === "local"
              ? "Local Demo Mode — Simulated SNS Log (instance/demo_data.json)"
              : "AWS Mode — Recent Amazon SNS Events";
        }
        const badge = document.getElementById("nav-notif-badge");
        if (badge) {
          badge.textContent = data.count;
          badge.classList.toggle("d-none", data.count === 0);
        }
        if (!data.notifications.length) {
          listEl.innerHTML = `<div class="text-center py-4 text-muted small">No notification events recorded yet. Make a booking or update your account to trigger an alert.</div>`;
          return;
        }
        listEl.innerHTML = data.notifications
          .map((n) => {
            const eventBadge =
              n.event_type === "BOOKING_CONFIRMED"
                ? "bg-success-subtle text-success"
                : n.event_type === "BOOKING_CANCELLED"
                ? "bg-danger-subtle text-danger"
                : "bg-primary-subtle text-primary";
            const ts = n.created_at ? n.created_at.replace("T", " ").slice(0, 16) + " UTC" : "";
            return `
              <div class="border rounded-3 p-3 bg-light">
                <div class="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-1">
                  <span class="badge ${eventBadge} rounded-pill">${escapeHtml(n.event_type)}</span>
                  <span class="small text-muted">${escapeHtml(ts)}</span>
                </div>
                <div class="fw-bold small mb-1">${escapeHtml(n.subject)}</div>
                <div class="small text-secondary mb-1">${escapeHtml(n.message)}</div>
                <div class="d-flex flex-wrap justify-content-between small text-muted mt-1">
                  <span><i class="bi bi-envelope me-1"></i>${escapeHtml(n.recipient_email)}</span>
                  <span class="badge bg-white text-secondary border">${escapeHtml(n.channel || n.status)}</span>
                </div>
              </div>
            `;
          })
          .join("");
      } catch (err) {
        listEl.innerHTML = `<div class="alert alert-danger small mb-0">${escapeHtml(err.message)}</div>`;
      }
    };
    notifModal.addEventListener("show.bs.modal", loadNotifications);
    const refreshBtn = document.getElementById("refresh-notifications-btn");
    if (refreshBtn) refreshBtn.addEventListener("click", loadNotifications);
  }

  // 8. Admin Edit Listing Modal backed by PUT /api/listings/<listing_id>
  const editModalEl = document.getElementById("editListingModal");
  const editForm = document.getElementById("edit-listing-form");
  if (editModalEl && editForm) {
    editModalEl.addEventListener("show.bs.modal", async (event) => {
      const btn = event.relatedTarget;
      const listingId = btn ? btn.getAttribute("data-listing-id") : null;
      if (!listingId) return;
      try {
        const data = await apiFetch(`/api/listings/${encodeURIComponent(listingId)}`, { method: "GET" });
        const item = data.listing;
        editForm.dataset.listingId = item.listing_id;
        document.getElementById("edit-listing-id-label").textContent = item.listing_id;
        editForm.elements.travel_type.value = item.travel_type || "flight";
        editForm.elements.provider_name.value = item.provider_name || "";
        editForm.elements.title.value = item.title || "";
        editForm.elements.origin.value = item.origin || "";
        editForm.elements.destination.value = item.destination || "";
        editForm.elements.departure_date.value = item.departure_date || "";
        editForm.elements.departure_time.value = item.departure_time || "09:00";
        editForm.elements.arrival_time.value = item.arrival_time || "12:00";
        editForm.elements.duration.value = item.duration || "";
        editForm.elements.seat_class.value = item.seat_class || "Standard";
        editForm.elements.price.value = item.price;
        editForm.elements.total_capacity.value = item.total_capacity;
        editForm.elements.available_seats.value = item.available_seats;
        editForm.elements.rating.value = item.rating;
        editForm.elements.amenities.value = Array.isArray(item.amenities) ? item.amenities.join(", ") : "";
        editForm.elements.description.value = item.description || "";
        editForm.elements.status.value = item.status || "active";
      } catch (err) {
        showToast(`Failed to load listing: ${err.message}`, "danger");
      }
    });

    editForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const listingId = editForm.dataset.listingId;
      if (!listingId) return;
      const submitBtn = editForm.querySelector("button[type='submit']");
      if (submitBtn) submitBtn.disabled = true;
      try {
        const fd = new FormData(editForm);
        const payload = Object.fromEntries(fd.entries());
        payload.price = parseFloat(payload.price);
        payload.total_capacity = parseInt(payload.total_capacity, 10);
        payload.available_seats = parseInt(payload.available_seats, 10);
        payload.rating = parseFloat(payload.rating);
        await apiFetch(`/api/listings/${encodeURIComponent(listingId)}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        showToast(`Listing ${listingId} updated! Reloading...`, "success");
        setTimeout(() => window.location.reload(), 650);
      } catch (err) {
        showToast(err.message, "danger");
        if (submitBtn) submitBtn.disabled = false;
      }
    });
  }

  // 9. Prevent accidental double-submit on booking confirmation form
  document.querySelectorAll("form[data-disable-on-submit]").forEach((form) => {
    form.addEventListener("submit", () => {
      if (!form.checkValidity()) return;
      const btn = form.querySelector("button[type='submit']");
      if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span class="spinner-border spinner-border-sm me-2"></span>Processing...`;
      }
    });
  });

  // Expose helper safely for small inline checks
  window.TravelGo = { apiFetch, showToast };
});
