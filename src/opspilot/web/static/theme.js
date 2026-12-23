(function () {
  "use strict";
  try {
    var saved = window.localStorage.getItem("opspilot-theme");
    if (saved === "light" || saved === "dark") {
      document.documentElement.dataset.theme = saved;
    }
  } catch (err) {
    /* storage unavailable: keep system theme */
  }
})();
