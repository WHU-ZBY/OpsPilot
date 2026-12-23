(function () {
  "use strict";

  function showError(form, message) {
    var errorEl = form.querySelector("[data-form-error]");
    if (!errorEl) return;
    errorEl.textContent = message;
    errorEl.hidden = false;
  }

  function bindForm(form) {
    if (form.dataset.bound === "1") return;
    form.dataset.bound = "1";
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      var action = form.dataset.action;
      var alertId = form.dataset.alertId;
      var errorEl = form.querySelector("[data-form-error]");
      if (errorEl) {
        errorEl.hidden = true;
        errorEl.textContent = "";
      }
      var button = form.querySelector('button[type="submit"]');
      var originalLabel = button ? button.textContent : "";
      var path = "";
      var payload = {};
      if (action === "silence") {
        var untilRaw = form.elements.until.value;
        var reason = form.elements.reason.value.trim();
        if (!untilRaw) {
          showError(form, "请选择静默截止时间");
          return;
        }
        var parsed = new Date(untilRaw);
        if (Number.isNaN(parsed.getTime())) {
          showError(form, "静默截止时间格式不正确");
          return;
        }
        if (!reason) {
          showError(form, "请填写静默原因");
          return;
        }
        path = "/api/v1/alerts/" + encodeURIComponent(alertId) + "/silence";
        payload = { until: parsed.toISOString(), reason: reason };
      } else if (action === "merge") {
        var incidentId = form.elements.incident_id.value.trim();
        if (!incidentId) {
          showError(form, "请填写目标事故 ID");
          return;
        }
        path = "/api/v1/alerts/" + encodeURIComponent(alertId) + "/merge";
        payload = { incident_id: incidentId };
      } else {
        return;
      }
      if (button) {
        button.disabled = true;
        button.textContent = "提交中…";
      }
      try {
        await window.OpsPilot.api(path, {
          method: "POST",
          body: payload,
          idempotencyKey: window.OpsPilot.newIdempotencyKey(),
        });
        window.OpsPilot.toast(action === "silence" ? "告警已静默" : "告警已并入事故", "info");
        form.reset();
        var region = document.querySelector("[data-live-region]");
        if (region) window.OpsPilot.refreshRegion(region, "manual");
        window.setTimeout(function () {
          window.location.reload();
        }, 1100);
      } catch (err) {
        showError(form, err.message || "操作失败，请稍后重试");
      } finally {
        if (button) {
          button.disabled = false;
          button.textContent = originalLabel;
        }
      }
    });
  }

  function init() {
    document.querySelectorAll("form[data-action]").forEach(bindForm);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
