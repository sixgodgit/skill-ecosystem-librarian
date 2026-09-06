# Hermes 部署方案

## 目标架构

Canon 不需要作为 HTTP 服务运行。它以 Hermes 插件形式在同一个 Hermes 进程内运行，档案文件单独持久化：

```text
Hermes 每轮任务
    ↓ pre_llm_call
Canon preflight
    ↓
注入候选技能 + 复活高置信 seed/archive
    ↓ pre_tool_call
未加载相关技能 → 阻断执行工具
已调用 skill_view → 放行执行工具
    ↓ on_skill_lifecycle / post_llm_call
记录借阅、成功率和复活结果
```

这个设计不依赖模型自觉遵守提示词。`pre_llm_call` 负责发现，`pre_tool_call` 负责硬门禁，后者是解决“模型知道但没有调用”的关键。

## 方案组成

| 组件 | 作用 |
| --- | --- |
| `scripts/canon_archive.py` | 持久化档案、召回、复活、观察和回退 |
| `scripts/index_hermes_skills.py` | 扫描 Hermes 的 `SKILL.md` 并建立初始档案 |
| 根目录 `plugin.yaml` | Hermes 插件清单 |
| 根目录 `__init__.py` | 注册 Hermes 生命周期钩子 |
| `.canon/archive.json` 或 `~/.hermes/canon/archive.json` | 技能档案和审计事件 |

## 部署方式 A：本地插件目录

适合当前 Canon 代码尚未发布到 GitHub 的情况。

### Linux/macOS/WSL

```bash
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
mkdir -p "$HERMES_HOME/plugins/canon-revival"
cp plugin.yaml __init__.py "$HERMES_HOME/plugins/canon-revival/"
cp -R scripts "$HERMES_HOME/plugins/canon-revival/"

hermes plugins enable canon-revival
```

### Windows PowerShell

```powershell
$hermesHome = if ($env:HERMES_HOME) { $env:HERMES_HOME } else { "$HOME\.hermes" }
$pluginHome = Join-Path $hermesHome "plugins\canon-revival"
New-Item -ItemType Directory -Force -Path $pluginHome | Out-Null
Copy-Item plugin.yaml, __init__.py -Destination $pluginHome -Force
Copy-Item scripts -Destination $pluginHome -Recurse -Force

hermes plugins enable canon-revival
```

如果 `hermes plugins enable` 提示插件未发现，先重启 Hermes 或执行 `hermes plugins` 让插件扫描完成。

## 部署方式 B：Git 插件安装

当 Canon 仓库已经包含本版本的 `plugin.yaml`、`__init__.py` 和 `scripts/` 后：

```bash
hermes plugins install sixgodgit/canon --enable
```

生产环境应固定不可变 commit，而不是跟随 `main`：

```bash
hermes plugins install sixgodgit/canon \
  --ref <40-character-commit-sha> --enable
```

安装第三方插件前应检查源码。Hermes 插件运行在主进程内，不是安全沙箱。

## 建立初始档案

扫描现有 Hermes 技能。可以重复指定多个技能根目录：

```bash
python3 scripts/index_hermes_skills.py \
  --root ~/.hermes/skills \
  --state ~/.hermes/canon/archive.json
```

Windows PowerShell：

```powershell
$state = "$HOME\.hermes\canon\archive.json"
python scripts\index_hermes_skills.py `
  --root "$HOME\.hermes\skills" `
  --state $state
```

如果已有 Canon 分类结果，也可以直接导入：

```bash
python3 scripts/canon_archive.py \
  --state ~/.hermes/canon/archive.json \
  import --input references/librarian-classification.json
```

推荐先扫描真实 `SKILL.md`，因为它包含当前技能的 `description`、`triggers` 和正文；分类 JSON 只适合补充历史统计。

## 配置

在 `~/.hermes/config.yaml` 中启用插件。插件 ID 是 `canon-revival`：

```yaml
plugins:
  enabled:
    - canon-revival
  entries:
    canon-revival:
      settings:
        state_path: ~/.hermes/canon/archive.json
```

不配置 `state_path` 时，默认使用 `$HERMES_HOME/canon/archive.json`。

## 验证闭环

1. 运行 `hermes plugins list`，确认 `canon-revival` 为 enabled。
2. 启动一个新 Hermes 会话，发送一个明确匹配低频技能的任务。
3. 日志中应看到 Canon 插件加载；模型上下文中应出现 `[Canon skill preflight]`。
4. 如果模型直接调用 `terminal`、`write_file` 等工具，`pre_tool_call` 应阻断并要求先调用 `skill_view`。
5. 模型调用 `skill_view` 后，重试原工具调用并继续任务。
6. 检查 `~/.hermes/canon/archive.json`，应出现 `resurrect`、`borrow`、`outcome` 事件。

## 定期主动复兴

任务级召回是主路径，周期复兴是补充路径。每周运行一次：

```bash
python3 scripts/canon_archive.py \
  --state ~/.hermes/canon/archive.json \
  cycle --limit 5
```

可使用 Hermes cron 或操作系统的定时任务执行；不要把周期复兴当成唯一召回机制。

## 故障策略

- 档案文件损坏：先恢复备份，不删除技能正文；插件应记录错误并暂时放行，避免阻断全部 Hermes 任务。
- 召回无结果：不阻断正常任务，说明技能元数据缺少触发词或描述，应重新运行索引。
- 隔离技能命中：只提示候选，不自动加载；显式授权仍由 Hermes 的审批机制负责。
- 插件升级：只替换插件代码，不覆盖 `~/.hermes/canon/archive.json`。
- 多进程 Hermes：为每个 profile 使用独立 `state_path`，避免多个进程同时写同一档案。

## 重要限制

Hermes 的插件钩子已经提供运行时接入点，但插件不能自动保证技能内容本身正确。召回质量仍取决于 `SKILL.md` 的名称、描述和触发词；因此新增技能必须同时维护这些字段。
