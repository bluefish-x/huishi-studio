# HuiShi-ComfyUI-Studio

本地 AI 出图创作工具套件：**出图工作台 + 图片库 + 提示词生成器**。  
面向 Windows / Python / pywebview，围绕 **ComfyUI + Anima / Krea2** 工作流使用。

## 用本机 AI 自动拉取并配置

你可以直接把下面这段提示词发给你本机的 AI（需要终端和文件读写权限），让它拉取本项目、按你的环境改路径、安装依赖并验证启动。把 `{...}` 换成本机实际值；**API Key 不要发在对话里**，由你本机填写或设置环境变量。

> 先注意：`D:\AI\`、`C:\Users\`、`D:\Programs\` 等只是**作者本机路径示例**，不是项目要求的目录结构；换一台电脑可能根本不存在，**不要照抄或创建这些目录**。先找本机真实路径，找不到就问用户。

```text
请帮我拉取并配置公开仓库 https://github.com/bluefish-x/HuiShi-ComfyUI-Studio 到 {目标目录}，并自动完成本机配置。

1. 先检查目标目录；为空则 git clone，非空则 git status，不要覆盖已有改动。阅读 README.md、AI_SETUP_PROMPT.md、DEPENDENCIES.md，安装 requirements.txt 依赖。
2. 先做依赖盘点（不要先改代码）：检查本机 Python 版本与路径、pywebview / Pillow 是否安装、WebView2、ComfyUI 是否可达、真实的 ComfyUI output 与 workflows 目录、端口占用；Key 只看存在与否，不要读取/打印。输出「已满足 / 缺失 / 可选」表。D:\AI\、C:\Users\、D:\Programs\ 只是作者示例路径，不是必需目录，不要假设它们存在，也不要创建。
3. 按本机真实路径替换代码里的硬编码常量（找不到就问我，不要编造）：
   auto_director/comfy_runner.py（OUTPUT、BASE）
   auto_director/studio_workflows.py（COMFY_WF、OUTPUT）
   auto_director/studio_translate.py（OLLAMA_EXE）
   image_manager/gallery_server.py（OUTPUT）
   image_manager/index_output.py（DEFAULT_OUTPUT）
   image_manager/auto_date_folders.py（OUTPUT、INDEX_SCRIPT）
   image_manager/patch_comfyui_view_fallback.py（SERVER，可选，不要擅自运行）
   以及各 .vbs / .bat 里的 Python、脚本路径。
   我的环境（未知项先问我）：Python={PYTHON}；ComfyUI={COMFY_DIR}；output={OUTPUT_DIR}；工作流={WF_DIR}；ComfyUI 地址={COMFY_URL}；Ollama={OLLAMA_EXE}。
4. 复制 auto_director/translate_config.example.json 为 translate_config.json，但不要读取、打印或提交我的 Key；提醒我自己填 Key 或设置环境变量 DEEPSEEK_API_KEY。
5. 做 python -m py_compile 和 git status 检查；确保 translate_config.json、shortcuts.json、.session_token、studio.sqlite*、runs.jsonl、bridge/、workflows/、*.log、studio_webview_data/、image_manager/webview_data/、切图结果/、.p*-backup/ 没有被跟踪。
6. 先启动提示词生成器验证环境：python auto_director/prompt_generator.py --serve --port 8767，检查 http://127.0.0.1:8767/api/config 和页面；再验证工作台 8766、图片库 8765 能启动（工作台会内嵌占用 8775/8777）。缺少 ComfyUI/模型/Key 时说明哪些功能仍不可用，不要自动下载。
7. 不要自动出图、跑 GPU、重绘、超分或修改工作流/数据库；不要删除 .anchor 文件；不要 git push / force reset。最后报告：依赖检查结果、改了哪些文件、启动命令、验证结果、还缺什么。
```

> 仓库是公开源码，**不包含** API Key、个人数据库、生成图片、模型/LoRA、ComfyUI 工作流模板、运行日志和 WebView 缓存。  
> 首次运行会在本机自动建空库、空索引；工作流、模型和 API Key 需要自己准备。

---

## 包含什么

### 1. 出图工作台（`auto_director/`）

桌面 / 本地网页应用，默认端口 **8766**。

- **工作流库**：扫描 ComfyUI 工作流目录，识别提示词节点、Seed、分辨率、LoRA、输出节点；支持 PNG 模板导入与映射。
- **自动化任务**：标签矩阵 + 工作流 + 组合方式（笛卡尔积/随机抽取/按位配对）→ AI 批量生成提示词（支持每组合多个变体）→ 串行出图（每条 N 张）→ 历史记录；旧“课题/素材”表保留兼容。
- **画师库**：收集/收藏画师，一键填入任务的“画风”行并带权重（如 `(@画师名:1.2)`）。
- **共享快捷键配置**：工作台与图片库共用 `auto_director/shortcuts.json`（首次从 `shortcuts.example.json` 复制）；属于本机个人配置，不提交。
- **重绘队列**：从图片库把图加入重绘 → 原提示词转中文/可编辑 → 转目标模型提示词 → 排队执行。
- **4x 超分队列**：从图片库把图加入超分 → 用超分工作流放大 → 结果回图片库索引并可归档到超分历史。
- **AI 补全 / 翻译**：DeepSeek 为主；可选 Ark / OpenAI 兼容接口 / Ollama 兜底。Key 只保存在本机 `translate_config.json` 或环境变量 `DEEPSEEK_API_KEY`。
- **运行引擎**：串行提交 ComfyUI `/prompt`，轮询 `/history`，支持暂停/继续/停止/重试/跳过；输出自动进入日期目录并触发图片库索引。
- **安全层**：`local_auth.py` 对本地 HTTP 服务做 Host/Origin 校验和一次性 token（`X-Huishi-Token`），token 存在本机 `.session_token`。

### 2. 提示词生成器（`auto_director/prompt_generator.py` + `prompt_lab.html`）

独立小工具，默认端口 **8767**，**不依赖工作流/ComfyUI**。

- **① 转换**：一段中文 + 选择 Anima / Krea2 → 对应格式的提示词（忠实翻译，不做 A/B）。
- **② 批量组合**：矩阵第一列是组名，后面是内容列（默认 3 行 × 4 列，可自由增删行/内容列；行、列删除均用 ×；默认全空；列头只写 1、2、3…）。支持笛卡尔积、随机抽取、按位配对；每个组合扩写成一份完整提示词；相同素材自动去重。
- 中文别名在 `prompt_lab_fragments.json`（荧、火神、雷神、沙滩、海边、冰激凌、笑容、泳装等；可自行增删）；未识别中文交给 LLM 翻译。
- `batch(..., variants=N, provider=...)` 支持同组合多变体，主要供工作台自动化任务调用。
- LLM 失败/校验不通过自动重试一次，再失败使用模板兜底（页面会标明）。

### 3. 图片库（`image_manager/`）

默认端口 **8765**；桌面版和浏览器版共用同一套服务。

- 建立 ComfyUI output 图片索引（SQLite/CSV，手动重建或自动日期归档后重建）。
- 画廊：筛选/搜索/排序、连续浏览、1–5 星评分、精选/废片/归档、项目/角色/标签/备注、自动保存、深链。
- 看图弹窗：放大、五星评分、精选，以及「加入重绘」「加入超分」入口。
- **✂ 左右切图**：无损切成左半/右半/原图三份，原图字节复制；支持 PNG/JPG/JPEG/WebP/BMP。
- 日期归档器 `auto_date_folders.py`：按日期移动图片，并用隐藏 `.anchor` 文件避免 ComfyUI SaveImage 文件名重复（**不要手动删除 anchor**）。
- `patch_comfyui_view_fallback.py`：可选给 ComfyUI `server.py` 的 `/view` 增加日期目录递归查找（自动备份，可回滚）。

---

## 环境要求

> 完整依赖矩阵（必需/可选/按功能需要）见 [`DEPENDENCIES.md`](DEPENDENCIES.md)。

- Windows 10/11
- Python **3.12 / 3.13**（作者环境 3.13）
- WebView2 运行时（pywebview 桌面窗口需要）
- `pip install -r requirements.txt`：`pywebview>=6.0`、`Pillow>=10.0`
- ComfyUI（工作台真实出图 / 图片库扫描需要）：默认 `http://127.0.0.1:8188`
- 模型/LoRA/工作流（自带或自己导入；仓库不附带）
- DeepSeek API Key（提示词生成器、AI 补全、翻译；可用 Ollama 兜底）
- Ollama（可选）

---

## 快速开始（PowerShell）

```powershell
git clone https://github.com/bluefish-x/HuiShi-ComfyUI-Studio.git
cd HuiShi-ComfyUI-Studio
pip install -r requirements.txt

# 1) 配置 LLM key（不要提交 translate_config.json）
Copy-Item auto_director\translate_config.example.json auto_director\translate_config.json
# 编辑 auto_director\translate_config.json 填入 DeepSeek Key
# 或者使用环境变量：$env:DEEPSEEK_API_KEY = "你的 Key"
```

### 启动提示词生成器（最先可用，不依赖 ComfyUI）

```powershell
python auto_director\prompt_generator.py --serve --port 8767 --open
```

### 启动工作台

```powershell
python auto_director\studio_app.py
# 打开 http://127.0.0.1:8766/
```

工作台会顺带拉起图片库（8775）和提示词生成器（8777）供内部 iframe 使用；独立启动时默认端口是 8765 / 8767，避免冲突。

### 启动图片库

```powershell
python image_manager\gallery_app.py          # 桌面窗口（8765）
python image_manager\gallery_server.py --open  # 浏览器版
```

### 启动脚本

双击 `auto_director\start_studio.vbs` / `启动绘世工作台.vbs` / `启动工作台.vbs` / `启动提示词生成器.vbs`，或图片库的 `.vbs`。  
**注意：仓库里的 `.vbs` 和 `.bat` 是作者机器的绝对路径，换电脑必须先改。**

---

## 配置与本地路径

### LLM 配置

`auto_director/translate_config.json`（模板：`translate_config.example.json`）：

```json
{
  "provider": "deepseek",
  "fallback_ollama": true,
  "deepseek": {
    "api_key": "你的 Key",
    "base_url": "https://api.deepseek.com",
    "model": "deepseek-chat"
  }
}
```

- 也可以用环境变量 `DEEPSEEK_API_KEY`；工作台设置页可填写/测试。
- 支持 `deepseek` / `ark` / `openai` / `ollama`；不填 Key 时提示词生成器仍可用模板兜底，但中文翻译/审美扩写会降级。

### 需要按本机情况修改的路径

| 文件 | 常量 / 内容 |
|---|---|
| `auto_director/comfy_runner.py` | `OUTPUT`（ComfyUI output 目录）、`BASE`（默认 `http://127.0.0.1:8188`） |
| `auto_director/studio_workflows.py` | `COMFY_WF`（ComfyUI 工作流目录）、`OUTPUT` |
| `auto_director/studio_translate.py` | `OLLAMA_EXE`（Ollama 路径；不用可改/留空） |
| `auto_director/studio_runner.py`、`studio_redraw.py`、`studio_upscale.py` | 引用 `comfy_runner.OUTPUT`；如单独改路径需同步 |
| `image_manager/gallery_server.py` | `OUTPUT`（ComfyUI output 目录） |
| `image_manager/index_output.py` | `DEFAULT_OUTPUT` |
| `image_manager/auto_date_folders.py` | `OUTPUT`、`INDEX_SCRIPT` |
| `image_manager/patch_comfyui_view_fallback.py` | `SERVER`（ComfyUI `server.py`，可选） |
| 各 `.vbs` / `.bat` | Python 路径、脚本路径 |

**关于这些路径**：`D:\AI\`、`C:\Users\`、`D:\Programs\` 是作者本机安装位置，不是项目要求，也不是依赖；换电脑可能不存在，**不要为了匹配代码而创建空目录**。先确认你本机的真实路径再替换；找不到对应项就先问，缺少 ComfyUI/模型/工作流时不会影响提示词生成器等基础功能。

**依赖不是文件夹**：Python 包（`pywebview`、`Pillow`）、WebView2、Python 3.12/3.13 属于运行依赖；ComfyUI、模型/LoRA、工作流、DeepSeek Key/Ollama 属于按功能可选的依赖。完整矩阵、检查顺序和哪些功能不需要 ComfyUI 见 [`DEPENDENCIES.md`](DEPENDENCIES.md)。  
本地安全环境变量（可选）：`HUISHI_ALLOWED_HOSTS`、`HUISHI_SPLIT_ROOTS`、`HUISHI_TEMPLATE_ROOTS`。

---

## 功能流程简述

```text
提示词生成器：中文输入 / 标签矩阵 → 别名解析 + 组合 → DeepSeek → 提示词（可复制）
工作台：工作流库 → 自动化任务（矩阵 + 工作流 + 组合方式）→ 生成提示词（多变体）
        → 串行出图 → 历史 / 图片库索引 → 评分/精选 → 重绘 / 超分 → 再入图片库
图片库：扫描 ComfyUI output → 索引 → 筛选/浏览/评分/分类/切图/重绘/超分
```

不绑定任何特定机场/账号/模型下载；仓库只提供本地工具代码。

---

## 目录结构

```text
HuiShi-ComfyUI-Studio/
├─ auto_director/
│  ├─ studio_app.py            # 工作台桌面入口
│  ├─ launcher.py              # 工作台窗口感知启动器（start_studio.vbs 调用）
│  ├─ shortcuts.py             # 共享快捷键配置
│  ├─ shortcuts.example.json   # 快捷键配置模板
│  ├─ studio_server.py         # 工作台 HTTP API（8766）
│  ├─ studio.html              # 工作台前端
│  ├─ studio_runner.py         # 出图/重绘/超分/批量队列引擎
│  ├─ studio_tasks.py          # 自动化任务（矩阵 → 提示词 → 图）
│  ├─ studio_artists.py        # 画师库
│  ├─ studio_redraw.py         # 重绘队列
│  ├─ studio_upscale.py        # 超分队列
│  ├─ studio_topics.py         # 旧课题/素材/变体
│  ├─ studio_workflows.py      # ComfyUI 工作流扫描/映射
│  ├─ studio_translate.py      # 翻译与 LLM 配置
│  ├─ studio_ai.py             # AI 补全
│  ├─ prompt_generator.py      # 提示词生成器后端
│  ├─ prompt_lab.html          # 提示词生成器页面（8767）
│  ├─ prompt_lab_fragments.json
│  ├─ local_auth.py            # 本地服务安全校验
│  └─ *.vbs / *.md
├─ image_manager/
│  ├─ gallery_app.py           # 图片库桌面入口
│  ├─ gallery_server.py        # 图片库 HTTP 服务（8765）
│  ├─ gallery.html
│  ├─ index_output.py          # output 索引
│  ├─ auto_date_folders.py     # 日期归档 + anchor
│  ├─ patch_comfyui_view_fallback.py
│  ├─ local_auth.py
│  └─ *.vbs / *.bat / *.md
├─ huishi-ui.css               # 共享 UI 样式
├─ requirements.txt
└─ .gitignore
```

AI 配置提示词见 [`AI_SETUP_PROMPT.md`](AI_SETUP_PROMPT.md)。

---

## 安全与隐私

**不要提交 / 公开以下内容：**

- `auto_director/translate_config.json`、`.env`、任何 API Key
- `auto_director/.session_token`、`image_manager/.session_token`
- `auto_director/studio.sqlite*`、`runs.jsonl`、`bridge/`、`workflows/`（导入模板）
- 日志、`studio_webview_data/`、`image_manager/webview_data/`
- `image_manager/切图结果/`、`output/`、`output/索引/`（索引/缩略图）
- `.p*-backup/`（本地备份）

仓库 `.gitignore` 已覆盖这些项。克隆后首次运行时这些文件会在本地重新生成；如果对接公共仓库，请先运行 `git status` 确认没有敏感文件。

---

## 常见问题

- **启动后页面提示未连接**：确认 Python 依赖已安装、端口 8765/8766/8767 未被占用、WebView2 已安装。
- **工作台没有工作流**：把 ComfyUI 工作流 JSON 放在 `COMFY_WF` 对应目录后，在工作台「工作流」页重新扫描；真实出图需要 ComfyUI 在 `8188`。
- **提示词生成器返回兜底**：检查 `DEEPSEEK_API_KEY` / `translate_config.json` 和网络；未识别中文/LLM 失败时会用模板兜底。
- **图片库为空**：确认 `gallery_server.py` 的 `OUTPUT` 指向实际 ComfyUI output，并点击「重新扫描」或运行 `image_manager\重建索引.bat`。
- **模型/LoRA/工作流不匹配**：本仓库不附带它们，需按你的 ComfyUI 环境准备并在工作台映射。

---

## 许可 / 使用范围

本项目是个人创作流程的本地工具源码集合，公开供学习、参考、修改与自用；第三方模型、LoRA、工作流、字体、图标等资源请遵守各自许可。仓库不包含任何 API Key 或用户图片数据。
