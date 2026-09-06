# Canon 档案与复活协议

## 为什么现有复兴机制不够

旧机制只有一个内存字典 `archived`，并且只在定期评估时按独特性抽样。它有四个结构性缺陷：

1. 归档记录随进程退出消失，不能形成技能履历。
2. `organize()` 遇到 archive 会 `continue`，导致归档技能从报告和发现路径中消失。
3. 复兴只看周期和独特性，不看当前任务，用户临时需要技能时不会被召回。
4. 没有记录“本次任务本来应该调用但没有调用”的遗漏，系统无法纠偏。

因此，低频技能不能再从发现路径移除。低频只代表“不要预加载”，不代表“不可检索”。

## 五个状态

| 状态 | 运行时行为 | 是否可发现 | 进入条件 |
| --- | --- | --- | --- |
| `hot` | 常驻加载 | 是 | 高频且稳定 |
| `normal` | 按需加载 | 是 | 常规技能或复活观察成功 |
| `seed_bank` | 不加载，只保留档案 | 是 | 低频、待观察、反熵保护 |
| `archive` | 深冻，只保留完整元数据 | 是 | 长期休眠；不再参与启动加载 |
| `isolation` | 不自动加载，显式授权后借阅 | 仅以受控候选显示 | 危险或需要隔离的技能 |

`archive` 和 `seed_bank` 都是可恢复状态；`isolation` 不是普通低频状态，必须走授权和审计。

## 档案结构

运行时状态默认写入 `.canon/archive.json`，不写入技能正文目录：

```json
{
  "schema_version": 1,
  "skills": {
    "pixel-art": {
      "name": "pixel-art",
      "layer": "archive",
      "metadata": {
        "category": "creative",
        "description": "Create pixel art and sprites",
        "triggers": ["pixel art", "sprite"]
      },
      "stats": {
        "use_count": 8,
        "success_count": 6,
        "failure_count": 1,
        "last_used_at": "2026-06-01T12:00:00+00:00",
        "last_recalled_at": "2026-06-09T12:00:00+00:00",
        "last_revival_at": null,
        "missed_opportunities": 2,
        "revival_attempts": 0
      },
      "archive": {
        "first_seen_at": "2026-06-01T12:00:00+00:00",
        "archived_at": "2026-06-01T12:00:00+00:00",
        "previous_layer": null,
        "observation_until": null
      }
    }
  },
  "events": []
}
```

档案必须保留触发词、别名、分类、描述、关联技能、正文或正文地址、代码哈希和来源版本。这样即使技能没有加载，也能被任务上下文召回；复活时再由上层 loader 加载正文。

## 请求生命周期

每个任务都必须执行以下协议，不能只依赖每月轮转：

```text
任务进入
  -> observe(task, selected=[])
  -> recall(task) 搜索 hot/normal/seed_bank/archive/isolation
  -> seed/archive 命中：resurrect 到 normal，设置观察截止时间
  -> isolation 命中：只返回候选，不自动调用
  -> 执行技能
  -> outcome(skill, success, task)
  -> 观察期结束：成功留在 normal，失败退回原层
```

`observe` 必须在模型制定计划前执行。若高置信候选没有被选中，则写入 `missed_opportunity` 事件；这比事后只统计“调用次数”更能发现技能被错误关闭的问题。

宿主 Agent 应将 `preflight` 作为唯一的常驻前置。它只加载小型元数据索引，不加载全部技能正文；因此不会把低频技能重新塞回热气层。

## 召回评分

不引入向量数据库也可以先保证召回闭环。当前实现按以下字段做轻量检索：

| 字段 | 权重 | 作用 |
| --- | ---: | --- |
| 名称 | 4.0 | 直接命中技能 |
| 别名 | 3.5 | 兼容旧名称和自然语言称呼 |
| 触发词 | 3.0 | 任务意图召回 |
| 标签/分类 | 2.0 | 领域召回 |
| 描述/关联/正文 | 1.0 | 语义补充 |

后续可以把 `recall()` 换成向量检索，但接口和审计事件保持不变。检索升级不应改变生命周期规则。

## 复活策略

### 即时复活

任务命中 `seed_bank` 或 `archive` 时，技能先进入 `normal` 观察态，默认观察 7 天。它不会直接进入 `hot`，避免一次偶然调用污染热气层。

### 定期复兴

周期复兴不是纯随机抽取，而是按以下分数排序并做领域去重：

```text
revival_score = uniqueness * 0.45
              + potential_value * 0.35
              + dormancy_days / 365 * 0.20
```

每轮最多复活 5 个，默认同一分类只选一个；同一技能 30 天内不重复主动复活。这样既保持生态多样性，也避免几个高频技能长期垄断。

### 失败回退

观察期成功：保留 `normal`，更新成功率。

观察期失败：恢复 `previous_layer`，增加失败记录，但不删除档案。

## CLI

```bash
# 从现有分类结果建立持久化档案
python3 scripts/canon_archive.py --state .canon/archive.json \
  import --input references/librarian-classification.json

# 每个任务开始前调用，包含深冻技能；高置信候选自动进入观察态
python3 scripts/canon_archive.py --state .canon/archive.json \
  preflight "制作一张像素风角色图"

# 仅检索，不自动改变技能状态
python3 scripts/canon_archive.py --state .canon/archive.json \
  recall "制作一张像素风角色图"

# 记录任务计划遗漏的候选
python3 scripts/canon_archive.py --state .canon/archive.json \
  observe "制作一张像素风角色图" --selected plan

# 命中后复活到观察态
python3 scripts/canon_archive.py --state .canon/archive.json \
  resurrect pixel-art --task "制作一张像素风角色图"

# 定期任务运行主动复兴
python3 scripts/canon_archive.py --state .canon/archive.json cycle --limit 5
```

## 不变量

1. 任何技能都不能因为低频而从档案中消失。
2. `recall()` 必须搜索 `seed_bank` 和 `archive`，不能只搜索已加载层。
3. 复活必须产生事件、原因和观察截止时间。
4. `isolation` 永远不能被普通召回自动加载。
5. 重新导入分类结果不能覆盖使用统计和复活历史。
6. 归档只释放运行时资源，不释放技能知识和可检索元数据。
