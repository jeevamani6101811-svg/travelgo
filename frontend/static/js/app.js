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

  // Seat selection interactivity
  const seatButtons = document.querySelectorAll(".tg-seat-btn:not([disabled])");
  const selectedSeatLabel = document.getElementById("selectedSeatLabel");
  const selectedSeatInput = document.getElementById("selectedSeatInput");
  if (seatButtons.length && selectedSeatLabel && selectedSeatInput) {
    seatButtons.forEach((btn) => {
      btn.addEventListener("click", () => {
        seatButtons.forEach((b) => {
          b.classList.remove("btn-primary", "text-white");
          b.classList.add("btn-outline-primary");
        });
        btn.classList.remove("btn-outline-primary");
        btn.classList.add("btn-primary", "text-white");
        const seat = btn.dataset.seat;
        selectedSeatLabel.textContent = seat;
        selectedSeatInput.value = seat;
      });
    });
  }
});
