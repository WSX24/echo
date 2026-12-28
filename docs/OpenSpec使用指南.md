# 回声 Echo · OpenSpec 团队使用指南

> 适用工具：OpenSpec CLI 1.4.1（`spec-driven` 工作流）。项目约定见 [openspec/config.yaml](../openspec/config.yaml)，当前正式规范见 [openspec/specs/](../openspec/specs/)。

## 1. OpenSpec 在回声里做什么

OpenSpec 是团队的需求与变更协作流程，不是 Echo 的运行依赖，不参与构建、启动、部署或 Android 打包。它解决的是：

- 跨 P3/P4 的接口和展示行为，在写代码前先有一份双方认可的验收场景；
- 已经合入并验证的行为有正式基线，后续修改能看清差异；
- 每次变更的动机、取舍、分工、测试证据和归档记录可追溯。

当前状态：

- `dev` 已包含 OpenSpec 初始化、团队共用的 Codex 技能和第一份正式基线。
- 已经沉淀的正式能力只有 `journal-photo-display`，对应 [共享照片基线规范](../openspec/specs/journal-photo-display/spec.md)。
- P2 等尚未合入或尚未纳入的模块，不要求补写历史提案或回溯整理全部规范。以后真正要改动时再按需新增或修改对应能力。
- 字段、枚举、HTTP 路径和 JSON 示例仍以 [接口文档](接口文档.md) 为唯一来源。OpenSpec 规范只写可观察行为和验收场景，不复刻字段表。

## 2. 安装、拉取与版本

### 2.1 每位成员安装一次 CLI

在各自电脑的 PowerShell 中执行，任意目录都可以：

```powershell
node --version        # 需要 >= 20.19.0
npm install -g @fission-ai/openspec@1.4.1
openspec --version    # 必须输出 1.4.1
```

- 团队统一使用 `1.4.1`，不要有人用旧版、有人用最新版。
- `npm install -g` 是安装到个人电脑的全局 npm 目录，不是安装进某个业务目录。
- 如果之前安装过其他版本，用上面的命令覆盖，再确认版本。
- 可选：设置 `OPENSPEC_TELEMETRY=0` 关闭匿名命令统计。
- 只需要个人安装工具。**不要每个人执行 `openspec init`**，初始化已由维护人完成并提交到 `dev`。

### 2.2 获取仓库文件

拉取最新 `dev` 后，仓库里应当能看到：

```text
openspec/
├── config.yaml
├── specs/
│   └── journal-photo-display/spec.md
└── changes/
    └── archive/
.codex/skills/
├── openspec-explore/SKILL.md
├── openspec-propose/SKILL.md
├── openspec-apply-change/SKILL.md
├── openspec-sync-specs/SKILL.md
└── openspec-archive-change/SKILL.md
```

`~/.codex/prompts` 等个人目录下的快捷命令不属于仓库，不需要提交。没有 `/opsx:*` 快捷入口时，可以直接让 Codex 使用仓库里的 `openspec-*` 技能，或在仓库根目录使用 `openspec` 命令。

## 3. 目录与职责

| 位置 | 含义 | 维护规则 |
|---|---|---|
| `openspec/config.yaml` | 中文写作、模块职责、测试、隐私等项目约定 | 维护人修改，独立评审 |
| `openspec/specs/<能力>/spec.md` | 当前已经确认并合入的正式行为 | 正常开发不直接手改，随变更归档更新 |
| `openspec/changes/<变更名>/` | 尚未完成或尚未归档的一次变更 | 功能负责人起草，P3/P4/负责人评审 |
| `openspec/changes/archive/` | 已归档的历史变更 | 只由归档流程写入 |
| `docs/接口文档.md` | 字段、枚举、数据格式的唯一来源 | 接口变化时同步更新，规范引用章节 |

角色分工：

- **负责人**：确定优先级，裁定有争议的行为边界；确认可以开始实现。
- **接入维护人**：维护 CLI 版本、技能、`config.yaml`、规范质量；统一归档；必要时升级工具走独立 PR。
- **P4（`media/`）**：模型、Schema、生成顺序、计数、原话保留、失败边界。
- **P3（`server/`）**：读取、校验、分组、页面、长图、分享与渲染行为。
- **P2（Android）**：涉及采集、上传、客户端展示等契约时参与确认；现有未合入工作不追溯改写成 OpenSpec 提案。

## 4. 哪些改动需要走 OpenSpec

| 适合走 OpenSpec | 继续普通 PR |
|---|---|
| 新增用户可见能力 | 错别字、文案微调 |
| 修改已有用户可见行为 | 纯排版或样式微调，不改变行为 |
| 跨 P3/P4/P2 的接口、数据或交接 | 注释、日志措辞、不改变行为的重构 |
| 排序、计数、去重、时间边界、错误码、兼容策略 | 只补测试、不改变既定契约 |

拿不准时先问维护人或负责人。流程的目的是减少返工，不是让所有提交都变重。

## 5. 标准开发流程

### 5.1 从最新 dev 开始

```powershell
git fetch origin --prune
git switch dev
git pull --ff-only origin dev
git switch -c feat/<主题>
```

已有业务分支（例如 P2）把最新 `origin/dev` 合并进自己的分支即可，不要基于未合入的工具分支继续做业务，也不要强推共享分支。

### 5.2 先写变更草案，不先改代码

需求清楚后，在 Codex 中可以输入：

```text
/opsx:propose 用几句话说明要改什么
```

或者直接要求 Codex 使用 `openspec-propose` 技能。等价的手工入口是：

```powershell
openspec new change <kebab-case-变更名>
```

变更名用小写英文和连字符，例如 `tighten-journal-text-assets`。提案需要补齐：

| 产物 | 写什么 |
|---|---|
| `proposal.md` | 为什么改、改什么、新增或修改哪些能力、影响哪些模块 |
| `specs/<能力>/spec.md` | 规范差异：新能力用 `ADDED Requirements`，修改已有行为用 `MODIFIED Requirements`，删除或改名按 OpenSpec 格式 |
| `design.md` | 跨模块变更必写：职责边界、数据与顺序由谁保证、兼容、取舍、风险、回退和未决问题 |
| `tasks.md` | 按模块分组的 `- [ ]` 任务，每项可验证，写明对应测试或人工验收 |

`design.md` 不是重复提案，而是回答怎么改和为什么这样改。只改文案等简单变更可按 schema 规则判断是否确实需要。

### 5.3 负责人和双方先确认验收场景

在改业务代码前：

1. 起草方列出已合入行为、拟修改行为、冲突和未决问题。
2. P3、P4（涉及 P2 时加上 P2）确认各自负责的场景、边界和样例。
3. 负责人裁定争议或明确延后，不把未定问题写成既定规范。
4. 双方共用同一份脱敏输入样例，避免各测各的。

跨 P3/P4 的变更建议先把 `openspec/changes/<变更名>/` 作为一份小提案 PR 合入 `dev`，之后两个模块的实现分支都引用同一个变更名。单模块小改动可以把提案和实现放在同一个功能分支。

### 5.4 实现、验证与提交 PR

```powershell
openspec validate <变更名> --strict
```

严格校验只检查规范格式、结构和场景写法，**不代表功能正确**。实现时：

- 用 `openspec-apply-change` 或人工按 `tasks.md` 实施；完成并验证后再把对应任务改成 `- [x]`。
- 规范场景要落到自动化测试或明确的人工验收项；只完成一部分时不要把未完成项勾掉。
- PR 引用变更名，列出提交 SHA、测试命令、实际结果、跳过项和未覆盖风险。
- P3/P4 测试入口见 [server/README.md](../server/README.md) 与 [media/README.md](../media/README.md)；环境、模型或真机不足的跳过项必须如实记录。
- 共享照片及后续相关行为，以自动化测试和实际页面、长图结果为准。校验通过不等于验收通过。
- 不提交真实照片、录音、逐字稿、标注原件、令牌、分享链接或其他私人数据。

### 5.5 合入后统一归档

所有相关实现都已合入 `dev` 且验收通过后，由维护人从最新 `dev` 开归档分支：

```powershell
git fetch origin
git switch dev
git pull --ff-only origin dev
git switch -c chore/archive-<变更名>
openspec archive <变更名>
openspec validate --all --strict
git status --short
```

归档会：

- 把变更中的规范差异正式合入 `openspec/specs/`；
- 把变更目录移到 `openspec/changes/archive/日期-<变更名>/`；
- 新建或修改正式规范。新建规范自动生成的 `Purpose` 若为 `TBD`，必须人工补写。

注意：`openspec archive` 被取消或未完成时也可能返回退出码 0。要实际检查主规范 diff、归档目录和校验输出，再提交独立归档 PR。跨模块变更只归档一次。

## 6. 写作与评审约定

- 团队文档使用中文，字段名、枚举和代码标识保留英文。
- 需求写可观察行为，规范性动词使用 `SHALL` 或 `MUST`；每个 `### Requirement` 至少有一个 `#### Scenario`，场景用 `WHEN` / `THEN` 描述。
- 修改已有需求时复制主规范中的完整 Requirement 块再修改，不要只写半段，否则归档可能丢信息。
- 规范只描述已确认要成立的行为；实现细节放 `design.md`，字段表留给接口文档。
- 正式基线只写已经合入并验证的行为。若发现已合入实现与预期契约不一致，单开一个 change 说明目标、兼容和验证，不要直接改主规范把现状写成理想。
- 只使用虚构或脱敏样例。模型权重、缓存、虚拟环境、`.env` 和本地数据目录不提交。

## 7. Git 与 GitHub 注意事项

- 所有开发、文档和归档 PR 的目标分支都是 `dev`。创建 PR 后先检查页面顶部的 `base:`。
- 由指定评审人审核，提交人不自行合并。
- 不直接向 `main` 提功能 PR，不强推受保护分支。
- GitHub 的 Revert 是按目标分支恢复内容。**要撤销哪个分支上的错误合并，Revert PR 的 base 就选哪个分支**；合并前确认 Files changed 只撤回预期改动。若出现大量意外删除，停止合并并联系维护人。
- 工具版本升级或重新生成技能由维护人单独提交 PR，不混入业务改动。

## 8. 命令速查

| 目的 | 命令 |
|---|---|
| 确认版本 | `openspec --version` |
| 查看正式规范 | `openspec list --specs` |
| 新建变更骨架 | `openspec new change <变更名>` |
| 查看变更状态 | `openspec status --change <变更名>` |
| 校验单个变更 | `openspec validate <变更名> --strict` |
| 校验全部 | `openspec validate --all --strict` |
| 查看变更列表 | `openspec list` |
| 归档已完成变更 | `openspec archive <变更名>`，随后检查并跑全量校验 |

`explore → propose → apply → archive` 分别对应仓库里的 `openspec-explore`、`openspec-propose`、`openspec-apply-change`、`openspec-archive-change` 技能；`openspec-sync-specs` 用于需要提前同步主规范的场景，日常以合入后统一归档为准。
