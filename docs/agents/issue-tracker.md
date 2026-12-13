# Issue 追踪：GitHub

本仓库的 issue 与规格以 **GitHub Issues** 承载，统一用 `gh` CLI 操作。

## 约定

- **新建 issue**：`gh issue create --title "..." --body "..."`（多行 body 用 heredoc）。
- **读取 issue**：`gh issue view <number> --comments`，用 `jq` 过滤评论并取 labels。
- **列出 issue**：`gh issue list --state open --json number,title,body,labels,comments --jq '[.[] | {number,title,body,labels:[.labels[].name],comments:[.comments[].body]}]'`，配合 `--label` / `--state` 过滤。
- **评论**：`gh issue comment <number> --body "..."`。
- **加/删标签**：`gh issue edit <number> --add-label "..."` / `--remove-label "..."`。
- **关闭**：`gh issue close <number> --comment "..."`。

repo 由 `git remote -v` 推断——在 clone 目录内 `gh` 自动识别。

## 是否把 PR 作为 triage 请求入口

**PRs as a request surface: no.**（若本仓库把外部 PR 当作需求入口，改为 `yes`；`/triage` 读此标志。）

设为 `yes` 时，PR 与 issue 走同一套标签与状态，用对应的 `gh pr` 命令：

- **读取 PR**：`gh pr view <number> --comments`；diff 用 `gh pr diff <number>`。
- **列出待 triage 的外部 PR**：`gh pr list --state open --json number,title,body,labels,author,authorAssociation,comments`，只保留 `authorAssociation` 为 `CONTRIBUTOR`、`FIRST_TIME_CONTRIBUTOR`、`NONE` 的（丢弃 `OWNER`/`MEMBER`/`COLLABORATOR`）。
- **评论 / 打标签 / 关闭**：`gh pr comment`、`gh pr edit --add-label`/`--remove-label`、`gh pr close`。

GitHub 的 issue 与 PR 共用同一编号空间，裸 `#42` 可能二者其一——先用 `gh pr view 42`，失败再回退 `gh issue view 42`。

## 当技能说“发布到 issue tracker”

创建一条 GitHub issue。

## 当技能说“获取相关工单”

运行 `gh issue view <number> --comments`。

## Wayfinding 操作

供 `/wayfinder` 使用。**map** 是一张承载 Notes / Decisions-so-far / Fog 的单 issue，**children** 是工单。

- **Map**：一张标签为 `wayfinder:map` 的 issue。`gh issue create --label wayfinder:map`。
- **子工单**：作为 map 的 GitHub 子 issue 关联（`gh api` 的子 issue 端点）。不支持子 issue 时，在 map 正文用任务列表挂子项，并在子 issue 正文顶部写 `Part of #<map>`。标签 `wayfinder:<type>`（`research`/`prototype`/`grilling`/`task`）。认领后指派给执行的开发者。
- **阻塞**：使用 GitHub 原生 issue 依赖——标准且 UI 可见。用 `gh api --method POST repos/<owner>/<repo>/issues/<child>/dependencies/blocked_by -F issue_id=<blocker-db-id>` 加边，`<blocker-db-id>` 是阻塞者的数字 **database id**（`gh api repos/<owner>/<repo>/issues/<n> --jq .id`，不是 `#number`）。GitHub 报告 `issue_dependencies_summary.blocked_by`（仅未关闭的阻塞者，即实时闸门）。不可用时回退为子正文顶部 `Blocked by: #<n>, #<n>`。所有阻塞者关闭即解除。
- **前沿查询**：列出 map 的未关闭子项，剔除有未关闭阻塞者或已有指派的；按 map 顺序取第一个。
- **认领**：`gh issue edit <n> --add-assignee @me`——会话的首次写操作。
- **解决**：`gh issue comment <n> --body "<答案>"`，再 `gh issue close <n>`，并在 map 的 Decisions-so-far 追加一个上下文指针（gist + 链接）。
