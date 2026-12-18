# auto_director（自动出图 / 自动提示词迭代）

## 示例一（参考图固定参数模板）

- 工作流 48 显示名改为 **示例一**（原「自动化示例一」）；模板 PNG 与参考图 `Krea2-2ST-20261218191022_00001__1.png` **sha 一致**。映射：提示词 365、Seed 268=**633862812572098**、分辨率 368=**16:9 / 1MP**、6 个 LoRA（Krea2_TextFusion 0.8 / kieed 0.6 / z3zz4 0.45 / Quasarcake 0.8 / MSK 0.4 / 安娜丝塔夏 0.85）、输出 271。
- 课题 **示例一**（id 9，已收藏）：`{extra}` 模板 + 参考图原始提示词；固定 Seed 633862812572098；16:9 / 1MP；1×1；不用素材、无 LoRA 覆盖、自动补位关。**除提示词外全部沿用参考图数据**；改「英文补充」（或清空英文后改中文补充）即可只变提示词。
- 旧「示例1（旧版 50 节点）」保持归档；不参与运行。
- 参考图复现实验（Run #8）：除了参考提示词末尾换行被工作台去掉（4160→4159）外参数一致，但生成结果**不是逐像素相同**（mean diff≈13.18）；要完全一致只能直接用原图文件。详见 `示例一说明.md`。

---

## 绘世出图工作台（Phase 3 · 自动运行）

Phase 3 新增 **串行出图引擎 + 轮次控制 + 导演桥 + 运行历史**（真实提交 ComfyUI）。

- **运行计划**：课题 → 每轮 M 张 × 共 N 轮；Seed 策略真正生效（每次随机 / 固定 / 列表）；比例、MP、LoRA 覆盖（模板没有的 LoRA 会追加进 `FantasticLoraLoaderMulti`）；只保留课题工作流里选中的正式输出节点（如 271），预览 SaveImage 移除；**变体多于计划张数时均匀取变体**（如 18 条变体跑 4 张 → 取 0/4/9/13，避免都落在同一场景）。
- **串行队列**：一次只跑一个本应用 Job；提交 `/prompt` → 轮询 `/history/{prompt_id}` → 定位输出文件（容忍日期归档器移动）→ 记录；不打断 ComfyUI 里手动任务。
- **状态控制**：开始 / 暂停（当前图完成后不再提交）/ 继续 / 停止（当前图默认等完成，未开始的任务取消）/ 失败重试（保留原 Seed）/ 跳过 / 结束运行。
- **失败处理**：ComfyUI 拒绝提交（HTTP/节点错误）、执行错误、等待超时（单张 20 分钟）都会写入任务错误并停下；可重试或跳过。
- **导演模式（模式 A）**：每轮结束写入 `bridge/round_N.json` 并进入 `等待导演提示词`；界面「读取导演桥」→ 编辑中文/英文 →「继续下一轮」；直接编辑桥文件里的 `prompt_en` / `prompt_zh` 也会被采用；支持中文自动翻译成英文（DeepSeek）。
- **多课题批量队列（P3 增强）**：运行页「批量运行」可加入多个课题，每个课题单独设置 **每轮张数 × 总轮数**（如 A：1×1=1 张，B：2×1=2 张）与模式；按队列顺序自动执行，一项完成自动开始下一项；某项失败/停止会暂停整批，可重试当前、跳过当前并继续、或停止整批；批次/批次项持久化，重启后暂停可恢复；单课题运行在批量进行时被禁止。接口：`/api/batches`、`/api/batches/<id>/{skip,stop}`。
- **预排模式**：自动跑完所有轮次。
- **记录**：`studio.sqlite` 新增 `runs / run_jobs`；`runs.jsonl` 每张一条（成功/失败）；运行历史页；每张显示中文提示词、英文折叠、Seed、耗时、prompt_id、输出图；`/api/run-image/<run>/<job>` 提供预览。
- **与归档器/图片库**：输出写入 ComfyUI output 后由现有日期归档器移动到 `YYYY-MM/YYYY-MM-DD/`，并自动重建图片库索引（P3 已验证索引有图、Seed/尺寸正确；**自动标签在 P4**）。
- **重启恢复**：应用重启时，正在跑的 Run/Job 标为 `interrupted`（可重试）；暂停/等待导演的 Run 保留状态（继续/结束）。
- **限制**：P3 只支持文生图工作流（如 `自动化示例一`）；超分/图生图需用独立流程。负向提示词沿用工作流模板（Krea2 cfg=1 时基本无效），不单独写入。

**文件**：`studio_runner.py`（引擎/导演桥）、`studio_server.py`（`/api/runs*`、`/api/run-image/*`）、`studio.html`（运行/历史页）、`comfy_runner.py`（`apply_loras` 支持追加缺失 LoRA）。  
**接口**：`POST /api/runs`、`GET /api/runs`、`GET /api/runs/<id>`、`POST /api/runs/<id>/{pause,resume,stop,continue,retry,skip}`。

---

## 绘世出图工作台（Phase 2 · 已完成）

Phase 2 新增 **素材库 + 课题库 + 课题创造**（只做资料/提示词，不提交出图）。

- **素材库**：6 类素材 `角色 / 场景 / 动作 / 风格 / 镜头 / 约束`；增删改查、收藏、标签、搜索、使用次数；删除被引用素材会提示引用了它的课题（再点一次可强制删除）。
  - **LoRA 预设（2026-12-18 调整）**：风格素材的 LoRA 预设已清空；默认出图**只使用 ComfyUI 模板里已有的 LoRA**（当前 6 个）。要临时改权重/追加新 LoRA，用课题编辑器的「LoRA 覆盖」（`name=weight` 每行；同名覆盖、模板没有的追加）；素材预设字段保留但留空，不再自动加 LoRA。`自动化示例一` 在 ComfyUI 里改过并保存后，工作台会清空旧模板，需要重新导入 PNG 模板（详见 `Phase3_批量运行与LoRA.md`）。
- **课题库**：课题列表、收藏、标签、状态（进行中/草稿/归档）、复制、归档、删除、搜索。
- **课题创造**：选工作流（已就绪）→ 选/新建素材 → 提示词模板（`{character} {scene} {action} {shot} {style} {constraint} {extra}`）→ 实时预览 → 自动组装变体（场景×动作×镜头；不足计划张数时按光线/氛围自动补位）→ 每轮张数 / 总轮数 / Seed 策略（每次随机 / 固定 / 列表）/ 比例 / MP / LoRA 覆盖。
- **导演/手动变体**：课题里可追加多行提示词为变体（source=导演/手动）；“重新组装结构化变体”不会删掉它们。
- **实时预览**：按当前素材/模板即时组装；修改素材后预览立即更新；已保存变体是快照，需要点“保存并重新组装变体/重新组装结构化变体”才更新。
- **干净新建 + AI 补全（P2 修订）**：
  - 新建课题所有字段留空、无占位提示；工作流/比例/Seed 不预选；MP/每轮/总轮为空；自动补位/收藏不勾选；素材全部未选；空课题可保存（0 变体，卡片显示“未设置”）。
  - **「✨ AI 补全」**（DeepSeek）：写课题名或一句想法 → 自动补全标题/简介/自由标签/尺寸/轮次/Seed/模板/补充/负面/素材。**AI 不自动复用旧素材；旧素材只有你手动勾选才会用**；其余由 AI 自由新建（≤12 个，场景 2~3/动作 2~3/镜头 0~2/约束 0~1/风格 1，tag `AI补全`，LoRA 仅用现有预设；同名旧素材未勾选则忽略并提醒）；不覆盖你已填内容；新素材入库但课题需你点保存。逻辑在 `studio_ai.py`，接口 `POST /api/topics/ai-complete`。详见 `Phase2_修订说明.md`。
- **中英双轨（中文显示 / 英文执行）**：
  - 素材有 `prompt_zh`（界面显示）与 `prompt`（英文执行）；课题有 `extra_prompt_zh / extra_prompt`、`negative_zh / negative`；变体有 `prompt_zh`（显示）与 `prompt`（英文执行）
  - 界面里的素材提示词、变体提示词默认都是中文；英文收在「英文（执行用）」折叠区，可展开/修正
  - 只填中文（或只填英文）时，保存会自动翻译另一边：本机 Ollama `qwen2.5:3b`（`studio_translate.py`；结果缓存到 `translations` 表；自动启动 Ollama serve；保留角色名/画风名如 Anastasia、Quasarcake）
  - 素材编辑器有「中文 → 英文 / 英文 → 中文」按钮；追加导演变体写中文即可，保存时自动翻译成英文
  - 自动翻译是小模型草稿，英文可在折叠区手动修正；演示数据的中英文都已人工整理
  - P3 提交 ComfyUI 时使用英文 `prompt`；中文只用于显示/阅读
- **演示数据**：素材 5 个（安娜丝塔夏 / 白花田 / 回眸 / Quasarcake + 极光 / 无武器）与课题「春日下午的白花田」（自动化示例一、9:16、1MP、每轮 2 张 × 2 轮、4 条变体、收藏）——可改可删。
- 数据表：`studio.sqlite` 新增 `assets / topics / topic_assets / variants / translations`；逻辑在 `studio_topics.py`、`studio_translate.py`；接口 `/api/assets*`、`/api/topics*`、`/api/variants*`、`/api/translate`。
- 翻译服务：**默认 DeepSeek API**（`https://api.deepseek.com`，模型 `deepseek-chat`）；在「设置 → 翻译服务」填 API Key、保存、测试。Key 只保存在本机 `auto_director/translate_config.json`（界面不回显完整 Key；支持环境变量 `DEEPSEEK_API_KEY`）；未填 Key 或远程失败时可回退本机 Ollama `qwen2.5:3b`（可关闭回退）。
  - 也支持豆包/火山方舟（OpenAI 兼容，Base URL `https://ark.cn-beijing.volces.com/api/v3`，模型填推理接入点 ID）和通用 OpenAI 兼容接口。
  - 翻译结果按「服务商+模型」缓存到 `translations` 表；切换服务商后重新翻译；设置页可「清除翻译缓存」。
  - 术语表：角色中文名按素材表映射到英文名（安娜丝塔夏 → Anastasia）；画风/LoRA 触发词保持英文。
  - 3B 本地模型实测会把人名/画风译偏（如 Anna Stasia、阿乌拉），所以默认改为 DeepSeek；Ollama 仅作兜底。

**P2 未做**：真正提交 ComfyUI / 轮次执行（P3）、图片库自动标签（P4）、导演闭环（P5）。

---

## 绘世出图工作台（Phase 1 · 已完成）

桌面入口：桌面快捷方式 **绘世出图工作台**（或 `启动工作台.vbs`，或 `python studio_app.py`）。
窗口标题 `绘世出图工作台`，127.0.0.1:8766，与「绘世图片库」同为 pywebview 桌面应用（黑色标题栏、默认不置顶、可选置顶）。

Phase 1 只做 **应用骨架 + 工作流库**；课题/素材/运行/历史/设置 在侧栏显示为 P2/P3/P5 占位页。

### 文件

| 文件 | 作用 |
|---|---|
| `studio_app.py` | pywebview 桌面应用（黑色标题栏、图标、置顶开关、选 PNG 对话框） |
| `studio_server.py` | 本地服务 127.0.0.1:8766 + 工作流库 API |
| `studio.html` | 工作台界面 |
| `studio_workflows.py` | 扫描工作流、重复检测、模板导入、参数映射、输出选择、Dry-run |
| `studio.ico` | 工作台图标（照片 + 播放徽标） |
| `studio.sqlite` | 工作流状态/备注/模板映射/Seed 默认值（工作流库数据） |
| `workflows/<slug>/` | 模板 PNG、`api_prompt.json`、`mapping.json`、`cover.jpg` |
| `启动工作台.vbs` | 启动桌面应用 |

### 当前已准备的工作流（2 个常用）

- **`Krea2_超分_UltimateSD4x_跳过手脸修复`（17 节点，常用，已就绪，超分放大）**
  - 源：`ComfyUI/user/default/workflows/Krea2_超分_UltimateSD4x_跳过手脸修复.json`
  - 模板：`Krea2-USD-20261218175635_00001_.png`（17 节点 API 图，2304×4104）
  - 映射：类型=超分放大；输入图 `900.LoadImage`（当前 `Krea2-2ST-20261218135728_00001__1.png`）；超分 `284.UltimateSDUpscale`（3 步、cfg1.0、denoise0.12、4xUltrasharp、1.5x）；Seed `276`；LoRA `370`；输出 **`285`**
  - 与原工作流节点重合度 100%（16/16）；Dry-run 通过（提示词会被忽略，支持改输入图/Seed/输出选择）
- **`自动化示例一`（21 节点，常用，已就绪，文生图）**
  - 源：`ComfyUI/user/default/workflows/自动化示例一.json`
  - 模板：`Krea2-2ST-20261218191022_00001__1.png`（你提供的 20 节点 API 工作流，16:9 1MP，8 步双采样）
  - 映射：提示词 `365.string_b`（保留 `string_a` 风格前缀 `zidiusArt, MSK, w10p, Kani2reR, `）；Seed `268`；分辨率 `368`（16:9 / 1MP）；LoRA `370`；输出选择 **`271` 二采成品**；`397` 预览分支自动忽略
  - 默认 Seed 策略：`每次随机`（可在详情里改成固定 Seed；后续 P3 会把它作为课题/运行选项，并支持固定值/列表）
- **`示例1`（旧版 50 节点）**：已归档，显示名 `示例1（旧版 50 节点）`，备注说明；不再与 `自动化示例一` 重复（你已把后者改成 21 节点简化版）。
- 其余 46 个工作流：备用/待准备；可后续手动导入模板（在详情里选 PNG）。
- 当前总计 **49 个**：常用 2、已就绪 2、待准备 46、归档 1、重复 0。

### 非 T2I 工作流支持（超分 / 图生图）

- 导入模板不再强制要求提示词节点：支持 `UltimateSDUpscale` 超分、`LoadImage` 输入图；自动识别 `kind = t2i / upscale / i2i / other`。
- 超分/图生图工作流的 Dry-run：提示词会被忽略（会提示），可改输入图文件名、Seed、输出选择、前缀。
- 导入时计算“模板 API 节点”与“原工作流 UI 节点”的类型重合度；&lt;50% 时页面提示可能选错模板，避免把文生图模板套到超分工作流上。
- 若选错 PNG：在详情里重新导入正确模板即可覆盖。

### 验收要点

1. 打开工作台：工作流库 49 个；`自动化示例一` 与 `Krea2_超分_UltimateSD4x_跳过手脸修复` 常用 + 已就绪；`示例1` 已归档。
2. 详情：参数映射、输出节点（271 选中 / 397 忽略）、Dry-run（不生成图片）、Seed 默认策略可见可改。
3. 重新扫描不丢状态/模板/备注；**不移动** ComfyUI 原工作流文件。
4. Phase 1 不生成任何图片；P2 才做课题/素材。

---

## 已接好的部分

`comfy_runner.py`：**直接接入 ComfyUI 8188 + 你当前工作流**，不用手动点运行。

它做的事：
1. 读取最新一张带 `prompt` 的 PNG（或 `--template 指定 PNG`），拿到 **API 格式工作流**
2. 自动识别并修改：
   - 提示词：`StringConcatenate.string_b`（没有时改 `CLIPTextEncode.text`）
   - Seed：`Seed (rgthree)` / KSampler 的 seed/noise_seed
   - 分辨率：`ResolutionSelector` 的 `aspect_ratio` + `megapixels`（或 EmptyLatentImage）
   - LoRA 权重：`FantasticLoraLoaderMulti` 的 `lora_data` / rgthree stack / 普通 LoraLoader
   - SaveImage 前缀，并去掉“预览用的 SaveImage”分支，避免重复图
3. POST `/prompt` 提交，轮询 `/history`，找到出图文件路径
4. 写 `runs.jsonl`（时间、课题、提示词、seed、尺寸、prompt_id、输出路径、耗时）

已实测：9:16、1MP、Krea2-2ST 工作流出图成功（约 236 秒/张；测试图已删）。
出图后由日期归档器自动移入 `output/YYYY-MM/YYYY-MM-DD/`，并自动重建索引。

### 用法

```powershell
# 试运行：只打印会改哪些节点，不提交
python comfy_runner.py --dry-run --prompt "..." --aspect 9:16 --seed 123

# 真正出图
python comfy_runner.py --prompt-file prompt.txt --aspect 9:16 --megapixels 1.0 --topic "春日花田"
python comfy_runner.py --prompt "..." --lora "krea2_auroraNostalgia-AURORAL-1.1_rank64_svd.safetensors=0.6"
```

参数：`--aspect` 支持 `1:1 / 2:3 / 3:2 / 3:4 / 4:3 / 9:16 / 16:9 / 21:9`；`--seed random|数字`；`--prefix`；`--template`；`--timeout`。

## 提示词迭代的三种模式

### A. 我在会话里当“导演”（推荐，能看图）
你给课题 → 我生成提示词 → 跑工作流 → **我看生成图** → 点评并改提示词/种子/LoRA 权重 → 继续下一张/下一轮。
- 优点：真正“看图改进”，能控制角色一致性、构图、光影、崩坏修复；可把好的自动标精选/评分。
- 代价：需要我在线；可一次给 N 轮，我在一轮里连续跑完再汇报。

### B. 无人值守（本机 Ollama）
本机已装 Ollama（`qwen2.5:3b`、`deepseek-r1:8b`），但目前没有视觉模型，且 3B 写复杂提示词偏弱。
- 适合：你预先给“风格模板 + 角色模板 + 场景清单”，Ollama 只负责批量换场景/动作，纯文本变体。
- 不能：看图后自我修正。要真正“获取图片后继续生成提示词”，需要接一个支持视觉的 API，或下载本地 VLM（额外显存/下载，8GB 显存需评估）。

### C. 混合
Ollama 批量生成变体（无人值守）→ 出图 → 我在会话里看图筛选/点评 → 我改下一批。

## 接入“你的工作流”的注意点

- 目前最新图内嵌的是 **Krea2-2ST（21 节点，4:3 1MP，8 步双采样，4 个 LoRA）**，`comfy_runner.py` 默认就用它。
- 你新保存的 `Krea2_FaceLit_FlowerField.json` 是 **UI 格式（49 节点，9:16，10 步 cfg1.8，含脸部/手部修复）**，不能直接 POST `/prompt`。要用它自动跑，先：
  1. 用这个工作流手动出一张图（生成后 PNG 里会带 API prompt），之后 runner 加 `--template 该图.png` 即可；或
  2. 我写 UI→API 转换（更费事，且自定义节点要逐个对）。
- 负向提示词：Krea2-2ST 的负向是 `ConditioningZeroOut`（cfg=1.0 无效），所以 runner 改负向不会生效；靠正向措辞和 face/hand 修复工作流。

## 每次给课题时，建议写清

1. 课题/主题（例：春日下午的白花田、雨夜车站、雪国公主）
2. 角色：安娜丝塔夏（固定外观）/ 波奇酱 / 其他
3. 风格：Quasarcake 厚涂 / AURORAL 复古极光 / zidiusArt 忧郁 / 混合权重
4. 尺寸：9:16 手机壁纸 / 4:3 / 其他；张数（每轮几张）
5. 停法：跑 N 轮 / 跑 N 张 / 我选定为止 / 时间上限
6. 是否允许 NSFW、是否要自动评分/精选/标签
7. 用哪个工作流：Krea2-2ST（现成）还是 FlowerField（需先出模板图）

## 文件

- `comfy_runner.py`：工作流运行器
- `runs.jsonl`：每次真实出图记录
- `prompt.txt`：可选的当前提示词文件
