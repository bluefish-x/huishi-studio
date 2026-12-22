# 给 AI 的拉取 / 配置提示词

把下面代码块整段复制给 AI（它需要有本机终端/文件读写权限）。  
先替换 `{...}` 里的内容；如果不知道某项，保留占位符并让 AI 先检查再问你。

> 重要：`D:\AI\`、`C:\Users\LHY\`、`D:\Programs\` 是作者本机路径示例，**不是项目依赖或必需目录**；另一台电脑可能没有，AI 不应假设存在，也不应创建它们。完整依赖矩阵见 [`DEPENDENCIES.md`](DEPENDENCIES.md)。

```text
你是一名 Windows 本地 Python 应用部署助手。请帮我拉取并配置 HuiShi-ComfyUI-Studio（绘世 Studio）。

【仓库】
https://github.com/bluefish-x/HuiShi-ComfyUI-Studio

【目标目录】
{REPO_DIR}（例如 D:\Projects\HuiShi-ComfyUI-Studio）

【我的环境（以下只是示例格式，不是要求；不知道的保留占位符，先检查再问我）】
- Python 可执行文件：{PYTHON}（示例：本机 Python 3.12/3.13 的 python.exe，不是固定目录）
- ComfyUI 根目录：{COMFY_DIR}（示例：作者机器 D:\AI\ComfyUI\ComfyUI；另一台电脑可能完全不同）
- ComfyUI output 目录：{OUTPUT_DIR}
- ComfyUI user/default/workflows 目录：{WF_DIR}
- ComfyUI 地址：{COMFY_URL}（默认 http://127.0.0.1:8188）
- Ollama 可执行文件：{OLLAMA_EXE}（没有就留空）
- LLM 服务商：{LLM_PROVIDER}（默认 deepseek；可选 ark / openai / ollama）

【任务】
1. 先检查目标目录是否为空；空则 git clone 仓库，非空则先 git status 并告诉我，不要覆盖已有改动。
2. 阅读 README.md、AI_SETUP_PROMPT.md、DEPENDENCIES.md 和目录内说明，理解依赖分类；安装 Python 依赖：pip install -r requirements.txt（使用我给的 Python；必要时创建 .venv）。
3. 先做依赖盘点（改代码之前）：检查 Python 版本、pywebview/Pillow、WebView2、ComfyUI 是否可达、真实 output/workflows 目录、端口、Key 是否存在（只判断存在，不读取/打印）。输出「已满足 / 缺失 / 可选」表。注意：D:\AI\、C:\Users\、D:\Programs\ 只是作者示例路径，不是依赖，也不是必需目录；不要假设存在，不要创建它们。
4. 根据盘点结果，把以下文件中的作者路径改成我的真实路径（找不到就问我，不要编造）：
   - auto_director/comfy_runner.py（OUTPUT、BASE）
   - auto_director/studio_workflows.py（COMFY_WF、OUTPUT）
   - auto_director/studio_translate.py（OLLAMA_EXE，如不用可留空）
   - image_manager/gallery_server.py（OUTPUT）
   - image_manager/index_output.py（DEFAULT_OUTPUT）
   - image_manager/auto_date_folders.py（OUTPUT、INDEX_SCRIPT）
   - image_manager/patch_comfyui_view_fallback.py（SERVER，可选，不要未经我同意就运行补丁）
   - 各 .vbs / .bat 启动脚本里的 Python 和脚本路径
5. 配置 LLM：从 auto_director/translate_config.example.json 复制出 auto_director/translate_config.json，但不要写入真实 Key 到任何会被 git 跟踪的文件；提醒我自己填写 Key，或让我设置环境变量 DEEPSEEK_API_KEY。不要要求我在聊天里发 Key，不要读取/打印 Key 的内容。
6. 做静态检查（python -m py_compile）、git status 检查；确认以下内容没有被跟踪/提交：
   translate_config.json、shortcuts.json、.session_token、studio.sqlite*、runs.jsonl、bridge/、workflows/、*.log、studio_webview_data/、image_manager/webview_data/、切图结果/、*.p*-backup/。
7. 先启动不依赖 ComfyUI 的提示词生成器验证环境：
   python auto_director/prompt_generator.py --serve --port 8767 --open
   访问/检查 http://127.0.0.1:8767/api/config（不要输出 Key），并能打开页面；如果没 Key，确认页面可打开且兜底可用即可。
8. 启动工作台（python auto_director/studio_app.py，默认 8766）和图片库（python image_manager/gallery_app.py，默认 8765）做只读验证：页面能开、接口无报错、端口不冲突。工作台启动后会自动占用 8775/8777 给内嵌图片库/提示词生成器，不要误杀。缺少 ComfyUI/模型/工作流时，说明哪些功能仍不可用，不要自动下载。
9. 暂时不要自动出图、不要跑重绘/超分/GPU 任务；需要出图或修改工作流时先问我。不要删除任何用户数据、.anchor 文件或已有数据库。
10. 不要 git push；不要 force reset；不要修改 git 历史。需要提交时先给我看 git diff --stat 和待提交文件列表。
11. 最后给我一份简明报告：依赖盘点结果、实际改了哪些文件、启动命令、验证结果、还缺什么（Key/工作流/模型/ComfyUI），以及下一步建议。

【安全红线】
- 绝不打印、复制、粘贴、提交 API Key 或 .session_token。
- 不要因为要测试就关闭 local_auth.py 的校验。
- 不要把 personal data / output / workflows 模板 / 数据库提交或上传。
- 不要自动下载/安装大型模型，除非我明确同意。
```

## 给 AI 的简短版（只想先拉取并跑起来）

```text
请克隆 https://github.com/bluefish-x/HuiShi-ComfyUI-Studio 到 {REPO_DIR}，先读 README.md、DEPENDENCIES.md，盘点本机 Python/pywebview/Pillow/WebView2/ComfyUI/真实 output 与 workflows 目录/端口/Key 是否存在（只判断，不打印 Key）。注意 D:\AI\、C:\Users\、D:\Programs\ 只是作者示例路径，不要假设存在也不要创建。然后按我的真实路径修改 comfy_runner.py、studio_workflows.py、studio_translate.py、gallery_server.py、index_output.py、auto_date_folders.py 和 .vbs 启动脚本；复制 translate_config.example.json 为 translate_config.json，但不要读取或写入我的 Key（我自己填或设 DEEPSEEK_API_KEY）；安装 requirements.txt，先确认 `python auto_director/prompt_generator.py --serve --port 8767` 可访问 /api/config，再检查工作台 8766 和图片库 8765 能启动。缺少 ComfyUI/模型/Key 时说明影响，不要自动下载/出图。不要提交/打印 Key、.session_token、数据库和运行数据。完成后给我依赖盘点、改动清单、启动命令和还缺什么。
```

## 手动命令（PowerShell 参考）

```powershell
git clone https://github.com/bluefish-x/HuiShi-ComfyUI-Studio.git
cd HuiShi-ComfyUI-Studio
python -m pip install -r requirements.txt

Copy-Item auto_director\translate_config.example.json auto_director\translate_config.json
# 手动编辑 translate_config.json 填 Key；或：
# $env:DEEPSEEK_API_KEY = "你的 Key"

# 只验证提示词生成器（不依赖 ComfyUI）
python auto_director\prompt_generator.py --serve --port 8767 --open

# 工作台 / 图片库
python auto_director\studio_app.py
python image_manager\gallery_app.py
```

## 需要 AI 重点检查的配置文件

| 文件 | 用途 |
|---|---|
| `auto_director/translate_config.json` | LLM 配置；从 example 复制；**不要提交**；也可用 `DEEPSEEK_API_KEY` |
| `auto_director/comfy_runner.py` | ComfyUI output 与地址 `BASE` |
| `auto_director/studio_workflows.py` | `COMFY_WF` / `OUTPUT` |
| `auto_director/studio_translate.py` | `OLLAMA_EXE` |
| `image_manager/gallery_server.py` | `OUTPUT` |
| `image_manager/index_output.py` | `DEFAULT_OUTPUT` |
| `image_manager/auto_date_folders.py` | `OUTPUT` / `INDEX_SCRIPT` |
| `image_manager/patch_comfyui_view_fallback.py` | 可选 ComfyUI `/view` 补丁目标 `SERVER` |
| `auto_director/*.vbs`、`image_manager/*.vbs`、`image_manager/重建索引.bat` | 本机 Python/脚本绝对路径 |

> 说明：工作台（`studio_app.py`）启动后会顺带启动 8775 的图片库和 8777 的提示词生成器供 iframe 使用；独立启动时默认分别是 8765 / 8767 / 8766。安全校验 token 保存在各目录 `.session_token`，服务返回 HTML 时会自动注入 token；不要把 token 文件提交或发给别人。
