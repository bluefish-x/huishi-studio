# 绘世 Studio（Huishi Studio）

本地 AI 出图工作台 + 图片库，面向 **ComfyUI + Krea‑2** 的桌面创作流程（Windows / Python / pywebview）。

本仓库包含两个配套应用：

- **绘世出图工作台（`auto_director/`）**：把 ComfyUI 工作流包成「课题」来批量出图——素材/课题、中英双轨提示词、串行引擎、暂停/继续/停止/重试、导演桥、多课题批量队列、运行历史、图片库联动。
- **绘世图片库（`image_manager/`）**：本地 output 图片索引 + 画廊——连续浏览、评分/精选/废片、项目/角色/标签/备注、自动日期归档、以及 **✂ 左右切图** 工具。

> 这是从个人实际使用中长出来的项目；**不含** API Key、数据库、生成图片、LoRA/模型、ComfyUI 工作流模板、运行日志与 WebView 缓存。使用前需要准备自己的 ComfyUI / 模型 / 工作流。

---

## 功能概览

### 出图工作台（`auto_director`）

- **工作流库**：扫描 ComfyUI `user/default/workflows`，识别提示词节点、Seed、分辨率、LoRA、输出节点；从 ComfyUI 生成的一张 PNG 导入模板并自动映射。
- **课题 / 素材**：角色、场景、动作、风格、镜头、约束六类片段；课题可自由组合模板、比例、MP、Seed 策略、每轮张数与轮数、LoRA 覆盖。
- **中文创作 / 英文执行**：界面中文提示词，执行英文；支持 DeepSeek 翻译（可选 Ark/OpenAI/Ollama 配置），静态缓存。
- **AI 补全**：根据课题名/简介生成完整课题与素材建议（不自动复用未选中的旧素材，尊重用户已选素材）。
- **串行出图引擎**：真实调用 ComfyUI `/prompt` 并轮询 `/history`；暂停、继续、停止、失败重试、跳过、结束；输出自动进日期目录并触发图片库索引。
- **导演模式（模式 A）**：每轮结束写 `bridge/round_N.json` 等待提示词，界面读取/编辑/继续下一轮。
- **多课题批量队列**：每个课题单独设置「每轮张数 × 总轮数」，按顺序自动执行；失败/停止暂停整批，可重试当前、跳过当前、停止整批。
- **运行历史**：每张图的中文提示词、英文、Seed、耗时、输出图；`runs.jsonl` 记录。

### 图片库（`image_manager`）

- 索引 ComfyUI output 的 PNG 元数据（模型、LoRA、Seed、提示词、尺寸等）→ SQLite / CSV；自动日期归档 `YYYY-MM/YYYY-MM-DD/`。
- 画廊：筛选/搜索/排序、连续浏览、`1–5` 评分、精选/废片/归档、项目/角色/标签/备注、自动保存、`#id=xx` 深链。
- **✂ 切图**：选择一张图 → 从中间无损切成「原图左边 / 原图右边 / 原图」，三张按 `01_ / 02_ / 03_` 放进一个文件夹；左右半用 PNG 像素级保存，原图按字节复制；支持 PNG/JPG/JPEG/WebP/BMP。
- ComfyUI 日期归档预览修复补丁（`patch_comfyui_view_fallback.py`）。

---

## 目录结构

```text
huishi-studio/
├─ auto_director/            # 绘世出图工作台
│  ├─ studio.html            # 工作台前端（单页）
│  ├─ studio_app.py          # pywebview 入口
│  ├─ studio_server.py       # 本地 HTTP API（默认 8766）
│  ├─ studio_runner.py       # 出图引擎 / 批量队列 / 导演桥
│  ├─ studio_topics.py       # 课题、素材、变体、翻译
│  ├─ studio_workflows.py    # ComfyUI 工作流扫描 / 模板映射
│  ├─ studio_translate.py    # 翻译与 LLM 配置
│  ├─ studio_ai.py           # AI 补全课题
│  ├─ comfy_runner.py        # ComfyUI API 与 LoRA 处理
│  ├─ translate_config.example.json
│  └─ *.md                   # 规划书 / 各阶段验收 / 示例一说明等
├─ image_manager/            # 绘世图片库
│  ├─ gallery.html           # 画廊前端（含 ✂ 切图）
│  ├─ gallery_app.py         # pywebview 入口
│  ├─ gallery_server.py      # 本地画廊服务器（默认 8765）
│  ├─ index_output.py        # 扫描元数据 → SQLite/CSV
│  ├─ auto_date_folders.py   # 自动日期归档
│  ├─ patch_comfyui_view_fallback.py
│  └─ README.md
├─ requirements.txt
└─ .gitignore
```

---

## 快速开始

环境：Windows 10/11、Python 3.12/3.13、WebView2 运行时、ComfyUI（已验证 0.49.2，默认 `http://127.0.0.1:8188`）、Krea‑2 相关模型/LoRA。

```powershell
pip install -r requirements.txt

# 1) 配置翻译 / AI 补全（按需；不配置也能用基础功能）
copy auto_director\translate_config.example.json auto_director\translate_config.json
# 编辑 translate_config.json，填入自己的 API Key

# 2) 按本机路径修改脚本里的常量（见下）
# 3) 启动
python auto_director\studio_app.py      # 工作台（默认 http://127.0.0.1:8766）
python image_manager\gallery_app.py     # 图片库（默认 http://127.0.0.1:8765）
```

### 需要按本机修改的路径

仓库里为了保持可读性，保留了一些原作者的本地路径；换机器时请改：

- `auto_director/studio_workflows.py`：ComfyUI `user/default/workflows`、`output` 路径；
- `auto_director/studio_runner.py` / `comfy_runner.py`：ComfyUI 地址、output、应用目录；
- `image_manager/gallery_server.py`：`OUTPUT`（ComfyUI output）；
- `image_manager/auto_date_folders.py`、`index_output.py`：output 与索引路径；
- `image_manager/切图结果/`：切图输出目录（默认在 `image_manager` 下）。

### 工作流准备

工作台需要一个已导入模板的 ComfyUI 工作流：

1. 在 ComfyUI 里打开并运行你的工作流，生成一张 PNG；
2. 工作台 → 工作流库 → 导入模板（选这张 PNG / 指定输出节点，如 2ST 的 `271`）；
3. 在课题里绑定该工作流并运行。

仓库**不包含** `auto_director/workflows/`（模板 PNG/API 提示词）、`studio.sqlite`、`runs.jsonl`、`bridge/`、WebView 缓存、日志——这些会在首次使用时自动生成，或由 ComfyUI 侧准备。

---

## 未包含 / 请勿提交

- `auto_director/translate_config.json`：**API Key**（仓库只提供 `translate_config.example.json`，`.gitignore` 已忽略真实配置文件）
- `auto_director/studio.sqlite`、`runs.jsonl`、`bridge/`、`workflows/`：个人课题、历史、导演桥、工作流模板
- `image_manager/切图结果/`、`webview_data/`、`*.log`
- 生成图片、LoRA/模型文件、参考图、截图（版权/隐私/体积原因）
- `复盘_为什么中道崩殂.md` 等个人复盘文档（如需要可自行加入）

> 安全提示：不要把 `translate_config.json`、任何 API Key 或 `studio.sqlite` 推到公开仓库；如果不慎提交过 Key，请立刻去对应平台吊销并重新生成。

---

## 已知限制

- 强 Windows / 本机路径 与 ComfyUI 版本（0.49.2 验证）；跨平台/跨机器需要改路径与少量 ctypes/pywebview 相关代码。
- 出图引擎串行执行；ComfyUI 单卡 8GB 下 2ST 约 4–5 分钟/张。
- 未附带自动化测试；代码以个人使用为主，接口与数据库结构可能随迭代变化。
- 图片库的 `切图` 是对解码后像素做无损裁切；EXIF 方向会按显示方向转正；原图字节不变。
- 尚未添加开源许可证；如需公开/商用，请先选择并补充 LICENSE。

---

## 相关文档

- 工作台：[auto_director/README.md](auto_director/README.md)、[规划书](auto_director/规划书.md)、[示例一说明](auto_director/示例一说明.md)
- 图片库：[image_manager/README.md](image_manager/README.md)
- 阶段验收：`auto_director/Phase1_验收.md`、`Phase2_验收.md`、`Phase3_验收.md`、`Phase3_批量运行与LoRA.md`
