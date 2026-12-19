# 绘世 · 工作台 / 图片库 / 提示词生成器（代码包）

> 打包时间：2026-12-19。这是三个本地小工具的**源码快照**，不包含 API Key、个人数据库、索引、日志和生成图片。

## 包里有什么

| 目录 | 内容 |
|---|---|
| `auto_director/` | 绘世出图工作台（Workbench）：课题/素材/工作流/运行/历史/AI 补全/批量运行 + 提示词生成器（转换 + 矩阵批量） |
| `image_manager/` | 绘世图片库：本地图片索引、画廊、评分/分类、左右切图、日期归档器（anchor 防重名）、ComfyUI `/view` 兜底补丁脚本 |
| `requirements.txt` | Python 依赖（pywebview、Pillow） |
| `.gitignore` | 防止把 Key、数据库、日志等提交进仓库 |

主要入口：

- 工作台：`auto_director/studio_app.py`（本地服务 + pywebview 窗口，默认端口 8766）
- 提示词生成器：`auto_director/prompt_generator.py`（默认网页端口 8767；`prompt_lab.html`；`prompt_lab_fragments.json`）
- 图片库：`image_manager/gallery_app.py`（桌面窗口）或 `gallery_server.py`（浏览器版，默认端口 8765）
- 可选：`auto_director/comfy_runner.py`（ComfyUI 提交/工作流工具）；`image_manager/patch_comfyui_view_fallback.py`（给 ComfyUI `server.py` 的 `/view` 加日期目录递归兜底，带备份）

## 没有包含的东西（需要自己配）

- **没有包含 `auto_director/translate_config.json`**：里面是 API Key；包内只有 `translate_config.example.json`。复制为 `translate_config.json` 后填自己的 Key，或设置环境变量 `DEEPSEEK_API_KEY`（工作台设置页也可以填）。
- **没有包含个人运行数据**：
  - `auto_director/studio.sqlite`、`runs.jsonl`、`bridge/`、`workflows/`（导入的工作流模板 PNG/API）、日志；
  - `image_manager/` 的 `webview_data/`、日志、`切图结果/`；
  - ComfyUI `output/索引/` 的 `index.sqlite`、缩略图；这些会在首次运行时/重建索引时生成。
- 没有包含生成图片、模型、LoRA、ComfyUI 本体、Ollama 模型。
- 工作台首次运行是空库；需要自己从 ComfyUI 导入工作流；图片库首次运行会扫描 `output` 并建索引。

## 环境要求

- Windows 11（代码里有 Windows 路径与本机启动脚本）
- Python 3.13（作者环境；3.10+ 大概率也可）
- `pip install -r requirements.txt`（`pywebview`、`Pillow`）
- ComfyUI（可选但工作台真实出图/图片库扫描需要）：默认地址 `http://127.0.0.1:8188`
- DeepSeek API Key（提示词生成器、工作台 AI 补全/翻译；或配置 Ollama 兜底）
- Ollama（可选；工作台自动翻译兜底，默认 `qwen2.5:3b`）

## 你需要改的本地路径

这些是作者机器上的路径，直接跑会找不到；按实际安装位置改：

| 文件 | 要改的内容 |
|---|---|
| `auto_director/studio_workflows.py` | `COMFY_WF`（ComfyUI 工作流目录）、`OUTPUT`（ComfyUI output 目录） |
| `auto_director/comfy_runner.py` | `OUTPUT`、`BASE`（ComfyUI 地址，默认 `http://127.0.0.1:8188`） |
| `auto_director/studio_translate.py` | `OLLAMA_EXE`（本机 Ollama 可执行文件路径；不用可留空/改） |
| `image_manager/gallery_server.py` | `OUTPUT`（ComfyUI output 目录）、端口默认 8765 |
| `image_manager/index_output.py` | `DEFAULT_OUTPUT`（ComfyUI output 目录） |
| `image_manager/auto_date_folders.py` | `OUTPUT`、`INDEX_SCRIPT`（自动归档/重建索引） |
| `image_manager/patch_comfyui_view_fallback.py` | `SERVER`（ComfyUI `server.py` 路径；可选补丁） |
| `auto_director/启动工作台.vbs` / `启动提示词生成器.vbs` | Python 路径、脚本路径 |
| `image_manager/启动图片库.vbs` / `启动图片库（浏览器）.vbs` / `重建索引.bat` | Python 路径、脚本路径 |

搜索 `D:\AI\`、`C:\Users\`、`D:\Programs\` 可以快速找到所有硬编码路径。

## 启动方式

### 提示词生成器（不依赖工作流/ComfyUI）

```powershell
python auto_director\prompt_generator.py --serve --port 8767 --open
```

- ① 转换：一段中文输入 + 选 Anima/Krea2 → 输出提示词
- ② 批量组合：默认 3×4 空矩阵（首列组名 + 3 个内容列，列头 1/2/3），可增删行/列；支持笛卡尔积、随机抽取 N、按位配对；每个组合扩写一份完整提示词
- 中文别名在 `auto_director/prompt_lab_fragments.json`；默认火神=原神玛薇卡、雷神=原神雷电将军、荧=Lumine，不对可直接改
- 配置文件：`auto_director/translate_config.json`（或 `DEEPSEEK_API_KEY`）
- 接口：`GET /api/config`、`POST /api/convert`、`POST /api/batch`（`matrix` 二维数组）

### 工作台

```powershell
python auto_director\studio_app.py
```

或改好路径后双击 `启动工作台.vbs`。打开 `http://127.0.0.1:8766/`；真实运行需要 ComfyUI 在 8188 且已导入工作流。

### 图片库

```powershell
python image_manager\gallery_app.py        # 桌面窗口
python image_manager\gallery_server.py     # 或浏览器版：http://127.0.0.1:8765/
```

首次启动需要 ComfyUI output 目录存在，会建 `output/索引/index.sqlite`。自动日期归档器 `auto_date_folders.py` 是可选的；它会在 output 根目录留下隐藏的 `.anchor` 文件来保证 SaveImage 文件名不重复，**不要手动删除这些 anchor**。

### ComfyUI `/view` 兜底（可选）

`image_manager/patch_comfyui_view_fallback.py` 给 ComfyUI `server.py` 的 `/view` 加日期目录递归查找；会先备份 `server.py.huishi.bak`，可回滚。不需要可不运行。

## 安全提醒

- 不要把 `auto_director/translate_config.json`、`studio.sqlite`、`runs.jsonl`、日志、`webview_data/`、`output/` 等提交到公开仓库；`.gitignore` 已覆盖常见项。
- 这个包本身没有 Key、没有数据库、没有个人图片。
- 启动脚本与 README 中包含作者本机的路径/示例名，使用前按上表替换。

## 说明文档

- `auto_director/README.md`：工作台的功能/阶段说明
- `auto_director/提示词生成器说明.md`：提示词生成器（转换/批量矩阵）的完整说明
- `image_manager/README.md`：图片库使用说明、切图、日期归档与 anchor 修复
