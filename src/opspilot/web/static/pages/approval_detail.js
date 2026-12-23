(function () {
  "use strict";

  function clearError(el) {
    if (!el) return;
    el.hidden = true;
    el.textContent = "";
  }

  function showError(el, message) {
    if (!el) return;
    el.textContent = message;
    el.hidden = false;
  }

  function valueLabel(value) {
    if (typeof value === "string") return value;
    return JSON.stringify(value);
  }

  var submitting = false;

  window.addEventListener("opspilot:sse", function (event) {
    var detail = event.detail || {};
    if (detail.name !== "approval.updated" || submitting) return;
    var panel = document.querySelector(".decision-panel");
    if (!panel) return;
    var data = detail.data || {};
    if (data.approval_id !== panel.dataset.approvalId) return;
    window.setTimeout(function () {
      window.location.reload();
    }, 700);
  });

  function renderDiff(container, base, text) {
    container.textContent = "";
    var parsed;
    try {
      parsed = JSON.parse(text);
    } catch (err) {
      var warn = document.createElement("p");
      warn.className = "diff-hint";
      warn.textContent = "JSON 解析失败：" + err.message;
      container.appendChild(warn);
      return;
    }
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
      var invalid = document.createElement("p");
      invalid.className = "diff-hint";
      invalid.textContent = "修改参数必须是 JSON 对象（键值对）。";
      container.appendChild(invalid);
      return;
    }
    var keys = [];
    Object.keys(base).forEach(function (key) {
      if (keys.indexOf(key) === -1) keys.push(key);
    });
    Object.keys(parsed).forEach(function (key) {
      if (keys.indexOf(key) === -1) keys.push(key);
    });
    keys.sort();
    keys.forEach(function (key) {
      var before = base[key];
      var after = parsed[key];
      if (before === undefined && after !== undefined) {
        var added = document.createElement("div");
        added.className = "diff-line diff-add";
        added.textContent = "+ " + key + ": " + valueLabel(after);
        container.appendChild(added);
      } else if (after === undefined) {
        var removed = document.createElement("div");
        removed.className = "diff-line diff-del";
        removed.textContent = "- " + key + ": " + valueLabel(before);
        container.appendChild(removed);
      } else if (JSON.stringify(before) !== JSON.stringify(after)) {
        var del = document.createElement("div");
        del.className = "diff-line diff-del";
        del.textContent = "- " + key + ": " + valueLabel(before);
        var add = document.createElement("div");
        add.className = "diff-line diff-add";
        add.textContent = "+ " + key + ": " + valueLabel(after);
        container.appendChild(del);
        container.appendChild(add);
      } else {
        var same = document.createElement("div");
        same.className = "diff-line";
        same.textContent = "  " + key + ": " + valueLabel(after);
        container.appendChild(same);
      }
    });
    if (!keys.length) {
      var empty = document.createElement("p");
      empty.className = "diff-hint";
      empty.textContent = "参数为空。";
      container.appendChild(empty);
    }
  }

  function askReauth() {
    return new Promise(function (resolve) {
      var dialog = document.getElementById("reauth-dialog");
      if (!dialog || typeof dialog.showModal !== "function") {
        var fallback = window.prompt("请输入登录密码完成 L2 再认证");
        if (!fallback) {
          resolve(null);
          return;
        }
        window.OpsPilot.api("/api/v1/auth/reauth", {
          method: "POST",
          body: { password: fallback },
          redirectOn401: false,
        })
          .then(function (result) {
            resolve((result.data && result.data.reauth_token) || null);
          })
          .catch(function (err) {
            window.OpsPilot.toast(err.message || "再认证失败", "error");
            resolve(null);
          });
        return;
      }
      var password = dialog.querySelector("#reauth-password");
      var errorEl = dialog.querySelector("[data-reauth-error]");
      var confirmBtn = dialog.querySelector("#reauth-confirm");
      var cancelBtn = dialog.querySelector("#reauth-cancel");
      var settled = false;

      function cleanup() {
        confirmBtn.removeEventListener("click", onConfirm);
        cancelBtn.removeEventListener("click", onCancel);
        dialog.removeEventListener("close", onClose);
      }

      function finish(value) {
        if (settled) return;
        settled = true;
        cleanup();
        if (dialog.open) dialog.close();
        resolve(value);
      }

      function onCancel() {
        finish(null);
      }

      function onClose() {
        finish(null);
      }

      async function onConfirm() {
        var value = password.value;
        clearError(errorEl);
        if (!value) {
          showError(errorEl, "请输入登录密码");
          password.focus();
          return;
        }
        var label = confirmBtn.textContent;
        confirmBtn.disabled = true;
        confirmBtn.textContent = "验证中…";
        try {
          var result = await window.OpsPilot.api("/api/v1/auth/reauth", {
            method: "POST",
            body: { password: value },
            redirectOn401: false,
          });
          var token = result.data && result.data.reauth_token;
          if (!token) throw new Error("未获取到再认证令牌");
          finish(token);
        } catch (err) {
          if (err.code === "ERR_AUTH") {
            showError(errorEl, "密码错误，再认证失败");
          } else {
            showError(errorEl, err.message || "再认证失败");
          }
        } finally {
          confirmBtn.disabled = false;
          confirmBtn.textContent = label;
        }
      }

      confirmBtn.addEventListener("click", onConfirm);
      cancelBtn.addEventListener("click", onCancel);
      dialog.addEventListener("close", onClose);
      password.value = "";
      clearError(errorEl);
      dialog.showModal();
      password.focus();
    });
  }

  function initDecision() {
    var form = document.querySelector("[data-decision-form]");
    if (!form) return;
    var panel = form.closest(".decision-panel");
    if (!panel) return;
    var requiresReauth = panel.dataset.requiresReauth === "true";
    var baseParams = {};
    var baseEl = document.getElementById("plan-base-params");
    if (baseEl) {
      try {
        baseParams = JSON.parse(baseEl.dataset.params || "{}");
      } catch (err) {
        baseParams = {};
      }
    }
    var editField = form.querySelector("[data-edit-field]");
    var editArea = form.querySelector("#edit-params");
    var diffArea = form.querySelector("#plan-diff");
    var errorEl = form.querySelector("[data-decision-error]");
    var reasonArea = form.querySelector("#decision-reason");
    var buttons = Array.prototype.slice.call(form.querySelectorAll("button[data-decision]"));
    var editLabel = null;

    function updateDiff() {
      if (!diffArea || !editArea) return;
      renderDiff(diffArea, baseParams, editArea.value);
    }

    if (editArea) {
      editArea.addEventListener("input", function () {
        if (editField) editField.hidden = false;
        updateDiff();
      });
    }

    function restore(button) {
      buttons.forEach(function (item) {
        item.disabled = false;
      });
      if (button && editLabel !== null && button.dataset.decision === "edit") {
        button.textContent = editLabel;
        editLabel = null;
      }
    }

    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      var submitter =
        event.submitter || form.querySelector('button[data-decision="approve"]');
      var decision = submitter && submitter.dataset.decision ? submitter.dataset.decision : "approve";
      clearError(errorEl);
      var reason = reasonArea ? reasonArea.value.trim() : "";
      if (!reason) {
        showError(errorEl, "请填写决策理由");
        if (reasonArea) reasonArea.focus();
        return;
      }
      if (decision === "edit" && editField && editField.hidden) {
        editField.hidden = false;
        updateDiff();
        if (submitter) {
          editLabel = submitter.textContent;
          submitter.textContent = "提交修改并批准";
        }
        if (editArea) editArea.focus();
        return;
      }
      var edits = null;
      if (decision === "edit") {
        try {
          edits = JSON.parse(editArea.value);
        } catch (err) {
          showError(errorEl, "修改参数不是合法 JSON：" + err.message);
          editArea.focus();
          return;
        }
        if (edits === null || typeof edits !== "object" || Array.isArray(edits)) {
          showError(errorEl, "修改参数必须是 JSON 对象");
          editArea.focus();
          return;
        }
        updateDiff();
      }
      buttons.forEach(function (item) {
        item.disabled = true;
      });
      var originalText = submitter ? submitter.textContent : "";
      if (submitter) submitter.textContent = "提交中…";
      try {
        var reauthToken = null;
        if (requiresReauth) {
          reauthToken = await askReauth();
          if (!reauthToken) {
            restore(submitter);
            if (submitter) submitter.textContent = originalText;
            return;
          }
        }
        var headers = {};
        if (reauthToken) headers["X-Reauth-Token"] = reauthToken;
        submitting = true;
        var result = await window.OpsPilot.api(
          "/api/v1/approvals/" + encodeURIComponent(panel.dataset.approvalId) + "/decision",
          {
            method: "POST",
            headers: headers,
            idempotencyKey: window.OpsPilot.newIdempotencyKey(),
            body: {
              decision: decision,
              reason: reason,
              expected_version: Number(panel.dataset.version || "0"),
              edits: edits,
            },
          }
        );
        var incidentId =
          (result.data && result.data.approval && result.data.approval.incident_id) ||
          panel.dataset.incidentId;
        if (result.status === 202) {
          window.OpsPilot.toast("已提交修改，方案将重新校验与分级", "info");
          window.setTimeout(function () {
            window.location.href = "/approvals";
          }, 1100);
          return;
        }
        var message =
          decision === "reject"
            ? "已驳回，事故已结束"
            : decision === "edit"
              ? "已提交修改并批准"
              : "已批准，事故已恢复执行";
        window.OpsPilot.toast(message, "info");
        window.OpsPilot.refreshBadge();
        window.setTimeout(function () {          if (incidentId) {
            window.location.href = "/incidents/" + encodeURIComponent(incidentId);
          } else {
            window.location.href = "/approvals";
          }
        }, 1100);
      } catch (err) {
        submitting = false;
        restore(submitter);
        if (submitter) submitter.textContent = originalText;
        var message = err.message || "决策提交失败";
        if (err.status === 409) {
          showError(errorEl, "审批已被处理或版本冲突：" + message + "（正在刷新最新状态）");
          window.setTimeout(function () {
            window.location.reload();
          }, 1400);
        } else if (err.code === "ERR_REAUTH_REQUIRED") {
          showError(errorEl, "需要 L2 再认证：请重新提交并输入登录密码");
        } else {
          showError(errorEl, "决策失败：" + message);
        }
        window.OpsPilot.toast(message, "error");
      }
    });
  }

  function init() {
    initDecision();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
