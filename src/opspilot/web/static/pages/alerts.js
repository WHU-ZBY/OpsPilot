(function () {
  "use strict";
  var pendingNewId = null;

  window.addEventListener("opspilot:sse", function (event) {
    var detail = event.detail || {};
    if (detail.name !== "alert.created" || !detail.data) return;
    pendingNewId = detail.data.id;
  });

  window.addEventListener("opspilot:region-refreshed", function (event) {
    if (pendingNewId === null || pendingNewId === undefined) return;
    var id = String(pendingNewId);
    pendingNewId = null;
    if (!/^\d+$/.test(id)) return;
    var row = document.querySelector('tr[data-alert-id="' + id + '"]');
    if (row) {
      row.classList.add("row-new");
      row.scrollIntoView({ block: "nearest" });
    }
  });
})();
