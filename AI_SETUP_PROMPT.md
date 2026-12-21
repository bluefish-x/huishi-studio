# 给 AI 的拉取 / 配置提示词

把下面代码块整段复制给 AI（它需要有本机终端/文件读写权限）。  
先替换 `{...}` 里的内容；如果不知道某项，保留占位符并让 AI 先检查再问你。

```text
你是一名 Windows 本地 Python 应用部署助手。请帮我拉取并配置 Huishi Studio（绘世 Studio）。

【仓库】
https://github.com/bluefish-x/huishi-studio

【目标目录】
{REPO_DIR}（例如 D:\Projects\huishi-studio）

【我的环境（不知道的保留占位符，先检查再问我）】
- Python 可执行文件：{PYTHON}（例如 C:\Users\me\AppData\Local\Programs\Python\Python313\python.exe）
- ComfyUI 根目录：{COMFY_DIR}（例如 D:\AI\ComfyUI\ComfyUI）
- ComfyUI output 目录：{OUTPUT_DIR}
- ComfyUI user/default/workflows 目录：{WF_DIR}
- ComfyUI 地址：{COMFY_URL}（默认 http://127.0.0.1:8188）
- Ollama 可执行文件：{OLLAMA_EXE}（没有就留空）
- LLM 服务商：{LLM_PROVIDER}（默认 deepseek；可选 ark / openai / ollama）

【任务】
1. 先检查目标目录是否为空；空则 git clone 仓库，非空则先 git status 并告诉我，不要覆盖已有改动。
2. 阅读 README.md、AI_SETUP_PROMPT.md 和目录内说明，安装依赖：pip install -r requirements.txt（使用我给的 Python；必要时创建 .venv）。
3. 检查硬编码路径（搜索 D:\AI\、C:\Users\、D:\Programs\ 等），把以下文件中的路径改成我的环境，并列出改动清单：
   - auto_director/comfy_runner.py（OUTPUT、BASE）
   - auto_director/studio_workflows.py（COMFY_WF、OUTPUT）
   - auto_director/studio_translate.py（OLLAMA_EXE，如不用可留空）
   - image_manager/gallery_server.py（OUTPUT）
   - image_manager/index_output.py（DEFAULT_OUTPUT）
   - image_manager/auto_date_folders.py（OUTPUT、INDEX_SCRIPT）
   - image_manager/patch_comfyui_view_fallback.py（SERVER，可选，不要未经我同意就运行补丁）
   - 各 .vbs / .bat 启动脚本里的 Python 和脚本路径
4. 配置 LLM：从 auto_director/translate_config.example.json 复制出 auto_director/translate_config.json，但不要写入真实 Key 到任何会被 git 跟踪的文件；提醒我自己填写 Key，或让我设置环境变量 DEEPSEEK_API_KEY。不要要求我在聊天里发 Key，也不要读取/打印 Key 的内容。
5. 做静态检查（python -m py_compile）、git status 检查；确认以下内容没有被跟踪/提交：
   translate_config.json、.session_token、studio.sqlite*、runs.jsonl、bridge/、workflows/、*.log、studio_webview_data/、image_manager/webview_data/、切图结果/、*.p*-backup/。
6. 先启动不依赖 ComfyUI 的提示词生成器验证环境：
   python auto_director/prompt_generator.py --serve --port 8767 --open
   访问/检查 http://127.0.0.1:8767/api/config（不要输出 Key），并能打开页面；如果没 Key，确认页面可打开且兜底可用即可。
7. 启动工作台（python auto_director/studio_app.py，默认 8766）和图片库（python image_manager/gallery_app.py，默认 8765）做只读验证：页面能开、接口无报错、端口不冲突。工作台启动后会自动占用 8775/8777 给内嵌图片库/提示词生成器，不要误杀。
8. 暂时不要自动出图、不要跑重绘/超分/GPU 任务；需要出图或修改工作流时先问我。不要删除任何用户数据、.anchor 文件或已有数据库。
9. 不要 git push；不要 force reset；不要修改 git 历史。需要提交时先给我看 git diff --stat 和待提交文件列表。
10. 最后给我一份简明报告：实际改了哪些文件、启动命令、验证结果、还缺什么（Key/工作流/模型/ComfyUI），以及下一步建议。

【安全红线】
- 绝不打印、复制、粘贴、提交 API Key 或 .session_token。
- 不要因为要测试就关闭 local_auth.py 的校验。
- 不要把 personal data / output / workflows 模板 / 数据库提交或上传。
- 不要自动下载/安装大型模型，除非我明确同意。
```

## 给 AI 的简短版（只想先拉取并跑起来）

```text
请克隆 https://github.com/bluefish-x/huishi-studio 到 {REPO_DIR}，阅读 README.md，按我的本机路径修改 comfy_runner.py、studio_workflows.py、studio_translate.py、gallery_server.py、index_output.py、auto_date_folders.py 和 .vbs 启动脚本；复制 translate_config.example.json 为 translate_config.json，但不要读取或写入我的 Key（我自己填或设 DEEPSEEK_API_KEY）；安装 requirements.txt，先确认 `python auto_director/prompt_generator.py --serve --port 8767` 可访问 /api/config，再检查工作台 8766 和图片库 8765 能启动。不要提交/打印 Key、.session_token、数据库和运行数据，不要自动出图。完成后给我改动清单、启动命令和还缺什么。
```

## 手动命令（PowerShell 参考）

```powershell
git clone https://github.com/bluefish-x/huishi-studio.git
cd huishi-studio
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
