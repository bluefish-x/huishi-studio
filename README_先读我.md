# HuiShi-ComfyUI-Studio · 说明入口

完整说明已整合到根目录 [`README.md`](README.md)；给 AI 的拉取/配置提示词见 [`AI_SETUP_PROMPT.md`](AI_SETUP_PROMPT.md)。

- **出图工作台**：`auto_director/studio_app.py`（默认 `http://127.0.0.1:8766`）
- **提示词生成器**：`auto_director/prompt_generator.py --serve --port 8767`（不依赖 ComfyUI）
- **图片库**：`image_manager/gallery_app.py`（默认 `http://127.0.0.1:8765`）
- **配置文件**：复制 `auto_director/translate_config.example.json` 为 `translate_config.json`，自己填 Key；不要提交该文件
- **首次准备**：`pip install -r requirements.txt`；按 `README.md` 修改本机 ComfyUI / Ollama / Python 路径

> 仓库不包含 API Key、数据库、生成图片、模型/LoRA、工作流模板、日志和 WebView 缓存。
