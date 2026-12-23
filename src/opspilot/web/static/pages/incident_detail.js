(function () {
  "use strict";

  var LABELS = { replan: "重规划", cancel: "取消", escalate: "升级转人工" };
  var BODIES = {
    replan: "将保留已完成产物并触发新一轮调查，确认继续？",
    cancel: "取消后事故将标记为 done，并关闭待审批项。",
    escalate: "升级转人工后将停止自动处置并标记为 escalated。",
  };
  var submitting = false;

  function currentIncidentId() {
    var region = document.querySelector("[data-live-region]");
    return region ? region.dataset.incidentId || "" : "";
  }

  window.addEventListener("opspilot:sse", function (event) {
    var detail = event.detail || {};
    if (detail.name !== "incident.updated" || submitting) return;
    var data = detail.data || {};
    var incidentId = currentIncidentId();
    if (!incidentId || data.incident_id !== incidentId) return;
    if (["done", "escalated", "failed"].indexOf(data.status) === -1) return;
    window.setTimeout(function () {
      window.location.reload();
    }, 800);
  });

  function onClick(event) {
    if (!(event.target instanceof Element)) return;
    var button = event.target.closest("button[data-action][data-incident-id]");
    if (!button || button.dataset.busy === "1") return;
    var action = button.dataset.action;
    var incidentId = button.dataset.incidentId;
    var label = LABELS[action] || action;
    window.OpsPilot.confirm({
      title: label + "确认",
      body: BODIES[action] || "确认执行该操作？",
      confirmLabel: label,
      danger: action !== "replan",
    }).then(async function (confirmed) {
      if (!confirmed) return;
      button.disabled = true;
      button.dataset.busy = "1";
      submitting = true;
      var reloading = false;
      try {
        await window.OpsPilot.api(
          "/api/v1/incidents/" + encodeURIComponent(incidentId) + "/actions",
          {
            method: "POST",
            body: { action: action },
            idempotencyKey: window.OpsPilot.newIdempotencyKey(),
          }
        );
        window.OpsPilot.toast(label + "已提交", "info");
        var region = document.querySelector("[data-live-region]");
        if (region) window.OpsPilot.refreshRegion(region, "manual");
        window.OpsPilot.refreshBadge();
        reloading = true;
        window.setTimeout(function () {
          window.location.reload();
        }, 1100);
      } catch (err) {
        window.OpsPilot.toast(err.message || "操作失败，请稍后重试", "error");
      } finally {
        submitting = false;
        if (!reloading) {
          button.disabled = false;
          button.dataset.busy = "0";
        }
      }
    });
  }

  document.addEventListener("click", onClick);
})();
