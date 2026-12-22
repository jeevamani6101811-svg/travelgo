document.addEventListener("DOMContentLoaded", () => {
  // Auto-dismiss flash alerts
  document.querySelectorAll(".alert").forEach((alert) => {
    setTimeout(() => {
      bootstrap.Alert.getOrCreateInstance(alert).close();
    }, 4500);
  });

  // Home page category tab switcher
  const categoryTabs = document.querySelectorAll(".tg-cat-tab");
  const categoryInput = document.getElementById("searchCategoryInput");
  if (categoryTabs.length && categoryInput) {
    categoryTabs.forEach((tab) => {
      tab.addEventListener("click", () => {
        categoryTabs.forEach((t) => t.classList.remove("active"));
        tab.classList.add("active");
        categoryInput.value = tab.dataset.category;
      });
    });
  }

  // Multi-seat selection with dynamic total price
  const seatButtons = document.querySelectorAll(".tg-seat-btn:not([disabled])");
  const selectedSeatLabel = document.getElementById("selectedSeatLabel");
  const selectedSeatInput = document.getElementById("selectedSeatInput");
  const totalPriceLabel = document.getElementById("totalPriceLabel");

  if (seatButtons.length && selectedSeatLabel && selectedSeatInput) {
    const basePrice = parseFloat(selectedSeatInput.dataset.price || "0");
    const selected = new Set();

    seatButtons.forEach((btn) => {
      btn.addEventListener("click", () => {
        const seat = btn.dataset.seat;
        if (selected.has(seat)) {
          selected.delete(seat);
          btn.classList.remove("btn-primary", "text-white");
          btn.classList.add("btn-outline-primary");
        } else {
          selected.add(seat);
          btn.classList.remove("btn-outline-primary");
          btn.classList.add("btn-primary", "text-white");
        }

        const list = Array.from(selected);
        selectedSeatLabel.textContent = list.length ? list.join(", ") : "None";
        selectedSeatInput.value = list.length ? list.join(",") : "1A";
        if (totalPriceLabel) {
          const count = Math.max(list.length, 1);
          totalPriceLabel.textContent = `$${(basePrice * count).toFixed(0)}`;
        }
      });
    });
  }
});
