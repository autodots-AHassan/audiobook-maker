// Classic, render-blocking on purpose: applies a saved Light/Dark choice to the
// color-scheme meta before first paint. No saved value means "match the system".
(function () {
  try {
    var saved = localStorage.getItem("color-scheme");
    if (saved === "light" || saved === "dark") {
      document.querySelector('meta[name="color-scheme"]').content = saved;
    }
  } catch (error) {
    // Storage can be unavailable (private windows, blocked site data).
  }
})();
