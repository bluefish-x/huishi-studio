# 依赖与路径说明（给人和 AI）

本文说明 **项目真正需要什么**，以及代码里出现的本地路径哪些只是作者机器示例。

## 1. 先理解：代码里的路径不是目录结构

你在代码/启动脚本里会看到：

```text
D:\AI\ComfyUI\ComfyUI\...
C:\Users\LHY\...
D:\Programs\deepseek\study\...
```

这些是**作者本机安装位置**，不是项目要求，也不是依赖。换一台电脑通常根本不存在这些目录；**不要照抄，也不要为了匹配它们去创建空目录**。

正确的做法：

1. 找到你机器上真实存在的 Python、ComfyUI、ComfyUI output、ComfyUI workflows、Ollama 等路径；
2. 修改代码里的路径常量 / 启动脚本；
3. 找不到的项要问用户，不要假设、不要编造、不要乱建目录。

## 2. 依赖矩阵

### 必需（运行核心功能）

| 依赖 | 说明 / 检查方式 |
|---|---|
| Windows 10/11 | 当前源码面向 Windows（pywebview、`.vbs`、Windows 路径）；Linux/macOS 需要自行适配 |
| Python 3.12 / 3.13 | 作者用 3.13；`python --version`；使用同一个 Python 安装依赖 |
| `pywebview>=6.0` | 桌面窗口入口 `studio_app.py` / `gallery_app.py` 需要 |
| `Pillow>=10.0` | 图片读取、索引、切图、缩略图 |
| WebView2 Runtime | pywebview 桌面窗口运行时；浏览器方式可绕过桌面窗口，但仍建议安装 |
| Python 标准库 | HTTP 服务、SQLite、JSON、线程、zip、hashlib 等，无需额外安装 |
| 空闲本地端口 | 工作台 8766；独立提示词生成器 8767；独立图片库 8765；工作台内嵌 8777 / 8775 |

一键检查（在本机 PowerShell 中执行，路径用你的实际路径）：

```powershell
python --version
python -m pip show pywebview Pillow
# ComfyUI 是否可达（真实出图/重绘/超分才必需）
Invoke-RestMethod http://127.0.0.1:8188/system_stats
```

### 按功能需要（可选）

| 依赖 | 什么时候需要 | 备注 |
|---|---|---|
| ComfyUI（作者环境 0.49.x，默认 `http://127.0.0.1:8188`） | 工作台真实出图、重绘、超分、批量运行 | 只扫描工作流文件/只用提示词生成器时不需要 ComfyUI 在运行 |
| ComfyUI output 目录 | 图片库索引、工作台读取结果、重绘/超分队列 | 常见为 `<ComfyUI>\output` |
| ComfyUI `user/default/workflows` 目录 | 工作台扫描/导入工作流 | 常见为 `<ComfyUI>\user\default\workflows` |
| ComfyUI 模型 / VAE / 文本编码器 / LoRA | 真实出图、重绘、超分 | **仓库不附带**；按你的 ComfyUI 与目标模型自备 |
| ComfyUI 工作流 JSON / 模板 PNG | 真实出图、4x 超分、I2I 重绘 | **仓库不附带**；需自己导入并映射节点 |
| DeepSeek API Key（或 `DEEPSEEK_API_KEY`） | AI 补全、翻译、提示词审美扩写 | 不填也能打开提示词生成器，走模板兜底；不打印/不提交 Key |
| Ark / OpenAI 兼容接口 | 可选替代 LLM | 在 `translate_config.json` 里配置 |
| Ollama + 模型（作者默认 `qwen2.5:3b`） | 可选：LLM 兜底 / 本地翻译 | 不装也能用；`OLLAMA_EXE` 为本地可执行文件路径 |
| Git | 拉取/更新仓库 | 只下载 ZIP 也可运行 |

### 提示词生成器单独使用（不依赖 ComfyUI）

只需要 Python + Python 依赖 + 可选 LLM Key：

- `python auto_director/prompt_generator.py --serve --port 8767 --open`
- 不读工作流、不写节点、不跑图；
- 没有 Key 时可勾选/设置「不调 LLM」，用组合素材兜底；
- 中文别名配置在 `auto_director/prompt_lab_fragments.json`。

## 3. 需要映射的路径常量

| 文件 | 常量 | 应为 | 说明 |
|---|---|---|---|
| `auto_director/comfy_runner.py` | `OUTPUT` | `<ComfyUI>\output` | 工作台/重绘/超分的结果与输入根目录 |
| `auto_director/comfy_runner.py` | `BASE` | `http://127.0.0.1:8188` | ComfyUI API 地址 |
| `auto_director/studio_workflows.py` | `COMFY_WF` | `<ComfyUI>\user\default\workflows` | 工作流扫描目录 |
| `auto_director/studio_workflows.py` | `OUTPUT` | `<ComfyUI>\output` | 同上 |
| `auto_director/studio_translate.py` | `OLLAMA_EXE` | `ollama.exe` 的真实路径或留空 | 可选 |
| `image_manager/gallery_server.py` | `OUTPUT` | `<ComfyUI>\output` | 图片库扫描根目录 |
| `image_manager/index_output.py` | `DEFAULT_OUTPUT` | `<ComfyUI>\output` | 索引脚本默认目录 |
| `image_manager/auto_date_folders.py` | `OUTPUT`、`INDEX_SCRIPT` | output 与 `index_output.py` 路径 | 自动归档器 |
| `image_manager/patch_comfyui_view_fallback.py` | `SERVER` | `<ComfyUI>\server.py` | 可选补丁，不要未经同意运行 |
| 各 `.vbs` / `.bat` | Python、脚本路径 | 本机 Python 与仓库路径 | 启动脚本 |

`studio_runner.py`、`studio_redraw.py`、`studio_upscale.py` 优先读取 `comfy_runner.OUTPUT`；只改了单个文件时注意保持一致。

## 4. 不需要 / 不能假设的东西

- **不需要**作者机器上的 `D:\AI\`、`C:\Users\LHY\`、`D:\Programs\` 目录存在，也不需要创建它们；
- 不需要把仓库放在特定盘符或特定用户名目录；
- 不需要 Node.js / npm 构建；前端是仓库内静态 HTML/CSS/JS；
- 不需要手动建数据库：工作台首次运行生成 `auto_director/studio.sqlite`；图片库首次扫描生成 `output/索引/index.sqlite` 和缩略图；
- 不需要 Docker（当前代码是 Windows 本地 Python + pywebview）；
- **不能**假设模型/LoRA/ComfyUI 工作流存在——它们不随仓库分发；
- **不能**假设 API Key 已配置——必须由用户本机填写，AI 不得索要或打印 Key。

## 5. 给 AI 的依赖检查顺序

1. 读 `README.md`、`AI_SETUP_PROMPT.md`、`DEPENDENCIES.md`；
2. 先盘点，不先改代码：
   - Python 路径/版本、pip 包 `pywebview`、`Pillow`、WebView2；
   - 用户真实的 ComfyUI 根目录、output、workflows、ComfyUI 地址（能否访问 `/system_stats`）；
   - 是否已有 `translate_config.json` / `DEEPSEEK_API_KEY` / Ollama（**只看是否存在，不读取/打印 Key**）；
   - 端口占用；
3. 输出一张表：依赖 / 状态（已满足/缺失/可选）/ 影响的功能 / 建议动作；
4. 只把代码里作者路径替换为用户真实路径；**不要创建 `D:\AI\` 等示例目录**；
5. 缺 ComfyUI/模型/工作流/Key 时，说明哪些基础功能仍可运行（提示词生成器、页面启动、空索引等），不要自动下载或自动出图；
6. 需要用户提供信息时列出最小问题清单（路径、是否要 GPU 出图、LLM 服务商等）。
