"use strict";

function roleName(role) {
  return { admin: "超级管理员", manager: "项管", member: "成员", reserve: "梯队队员" }[role] || role;
}

function memberGroups(member) {
  const names = (member.group_ids || []).map((id) => groupById(id)?.name).filter(Boolean);
  if (!names.length && member.group_name) names.push(member.group_name);
  return names;
}

function priorityCell(priority) {
  const level = { 高: "high", 中: "mid", 低: "low" }[priority] || "mid";
  return `<span class="prio prio-${level}"><i class="dot"></i>${esc(priority)}</span>`;
}

const systemHealthButton = document.getElementById("system-health-open");
if (systemHealthButton) {
  const dialog = document.getElementById("system-health-dialog");
  const summary = document.getElementById("system-health-summary");
  const findingsList = document.getElementById("system-health-findings");
  const sources = [["任务", dialog.dataset.taskUrl], ["成员", dialog.dataset.memberUrl]];
  const severityOrder = new Map([["critical", 0], ["error", 1], ["warning", 2], ["info", 3]]);

  dialog.addEventListener("close", () => {
    if (!dialog.open && systemHealthButton.isConnected && !systemHealthButton.disabled) {
      systemHealthButton.focus();
    }
  });

  systemHealthButton.addEventListener("click", async () => {
    if (systemHealthButton.disabled || dialog.open) return;
    summary.textContent = "正在检查任务和成员…";
    findingsList.textContent = "";
    findingsList.hidden = true;
    dialog.showModal();
    systemHealthButton.disabled = true;
    dialog.setAttribute("aria-busy", "true");

    try {
      const results = await Promise.allSettled(sources.map(async ([, url]) => {
        const response = await fetch(url, { headers: { Accept: "application/json" } });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const report = await response.json();
        if (!Array.isArray(report.findings)) throw new Error("Missing findings");
        return report.findings;
      }));

      const findings = [];
      summary.textContent = results.map((result, index) => {
        const [label] = sources[index];
        if (result.status === "rejected") return `${label}检查失败`;
        for (const finding of result.value) findings.push({ label, finding });
        return `${label}：${result.value.length} 项问题`;
      }).join(" · ");

      findings.sort((a, b) => (severityOrder.get(a.finding.severity) ?? 4) - (severityOrder.get(b.finding.severity) ?? 4));
      for (const { label, finding } of findings.slice(0, 5)) {
        const item = document.createElement("li");
        item.textContent = `${label}：${finding.message || finding.code}`;
        findingsList.append(item);
      }
      findingsList.hidden = !findings.length;
    } finally {
      dialog.removeAttribute("aria-busy");
      systemHealthButton.disabled = false;
    }
  });
}
