(function () {
  "use strict";
  const key = "fantasy-cards.theme";
  const root = document.documentElement;
  const themeColors = document.querySelectorAll('meta[name="theme-color"]');
  const systemMedia = Array.from(themeColors, (meta) => meta.media);

  function apply(value) {
    if (value === "light" || value === "dark") {
      root.dataset.theme = value;
    } else {
      delete root.dataset.theme;
    }
    themeColors.forEach((meta, index) => {
      meta.media = !root.dataset.theme ? systemMedia[index]
        : systemMedia[index] === `(prefers-color-scheme: ${value})` ? "all" : "not all";
    });
  }

  try {
    apply(localStorage.getItem(key));
  } catch (error) {
    if (error.name !== "SecurityError") throw error;
    // CSS continues to follow the system when browser storage is blocked.
  }

  document.addEventListener("DOMContentLoaded", () => {
    const select = document.getElementById("theme-choice");
    const status = document.getElementById("theme-status");
    select.value = root.dataset.theme || "system";
    select.addEventListener("change", () => {
      apply(select.value);
      status.textContent = "";
      try {
        if (select.value === "system") localStorage.removeItem(key);
        else localStorage.setItem(key, select.value);
      } catch (error) {
        if (error.name !== "SecurityError" && error.name !== "QuotaExceededError") throw error;
        status.textContent = "Theme changed for this page only. Browser storage is unavailable.";
      }
    });
    document.getElementById("theme-picker").hidden = false;
  });
})();
