# 绘世图片库（本地 output 图片索引 + 画廊）

把 `D:\AI\ComfyUI\ComfyUI\output` 里的所有图片（含 `一年前/`）建成可检索、可分类、可评分的本地画廊。

## 启动

- 桌面快捷方式：**绘世图片库** → 打开**独立桌面窗口**（pywebview 原生窗口，不经过浏览器，没有地址栏/标签页）
- 或双击：`D:\Programs\deepseek\study\image_manager\启动图片库.vbs`
- 命令行直接跑窗口：`python gallery_app.py`
- 想临时用浏览器看：双击 `启动图片库（浏览器）.vbs`，或 `python gallery_server.py --open`，地址 <http://127.0.0.1:8765/>

窗口启动时需要 2–3 秒；关闭窗口即退出应用（由应用自己启动的服务会一起停止）。若之前用浏览器版留下过服务，新窗口会直接复用。

## 功能

- **筛选**：底模 / 文件夹 / 项目（未填·已填）/ 角色（未填·已填）/ 标签（未填·已填）/ LoRA / 状态 / 评分（**未评分**·**已评分**·N 星以上）/ 排序（最新、评分、文件名、大小、底模）
  - 用「未评分」筛选后连续浏览，打完分的图会自动从列表消失并跳到下一张，不会重复碰到已评过的图
- **搜索**：文件名、正向/负向提示词、标签、项目、角色、备注、底模、LoRA
- **卡片**：缩略图（按需生成并缓存）、底模、状态、评分；`☆ 精选` 可一键标记/取消
- **连续浏览**：点右上角「▶ 连续浏览」从当前筛选的第一张开始看；大图界面可直接 `←/→` 切换，不用退出再点下一张
- **边看边打分**：点星星或按 `1–5` 立刻自动保存；「打分后自动下一张」默认开启（可关闭，设置会记住）；`0` 清除评分
- **快捷键**：`1–5` 评分、`0` 清除、`←/→` 上/下一张、`S` 精选、`X` 废片、`R` 原始、`Esc` 退出
- **自动保存**：评分、状态、项目、角色、标签、备注修改后自动保存（文字输入停顿 0.7 秒或失焦即保存），不再需要点“保存修改”
- **详情**：
  - 上方是「我的分类」：评分（放大星星）、状态、项目、角色、标签、备注；下方才是提示词与生成参数
  - 大图、提示词（正/负）、生成参数（底模、LoRA 及权重、Seed、Steps、CFG、采样器、调度器、尺寸、文件）
  - 一键复制正向 / 负向 / 全部参数
  - 打开所在文件夹、上一张 / 下一张、`#id=xx` 可收藏单张
- **桌面窗口**：黑色标题栏、经典「山和太阳」相册图标（窗口/任务栏/快捷方式统一）
- **窗口置顶开关**：默认**不置顶**；右上角「置顶」按钮可按需切换为「已置顶」，选择会记住（仅桌面应用显示，浏览器版没有）
- **重新扫描新图**：点右上角按钮（或运行 `重建索引.bat`），会保留已填写的项目/角色/标签/评分/状态/备注
- **✂ 切图（左右两半 + 原图）**：右上角「✂ 切图」→ 选择一张图（桌面端用系统文件选择器；浏览器版用文件上传）→「开始切图」：
  - 从正中间竖切成 **原图左边**、**原图右边**；结果新建一个文件夹放三张图：`01_原图左边_<原名>.png`、`02_原图右边_<原名>.png`、`03_原图_<原名>.<原格式>`（按 左→右→原图 顺序）；
  - **无损**：左右半是像素级裁切、不缩放不重采样、以 PNG 保存；原图按字节原样复制（不改格式、不重压缩）；JPEG 的原图仍是原 JPEG，左右半转 PNG 避免二次有损压缩；
  - 奇数宽度：左半 `floor(w/2)`、右半多 1 像素；支持 PNG/JPG/JPEG/WebP/BMP，单张 ≤200MB；
  - 结果显示三张预览 + 文件夹路径，可「打开文件夹」「再切一张」「复制文件夹路径」；
  - 结果目录：`D:\Programs\deepseek\study\image_manager\切图结果\<原名>_切图_<时间>\`（独立于 output，不会被图片库/日期归档器扫描）。

## 状态（生命周期）

| 状态 | 含义 |
|---|---|
| 原始 raw | 新生成，未处理 |
| 精选 selected | 想保留/做壁纸/交付 |
| 废片 rejected | 测试/不满意，可批量清理 |
| 已导出 exported | 已压缩/加水印/交付 |
| 归档 archive | 旧图（`一年前/` 默认归档） |

## 日期文件夹规则（2026-12 起）

```text
output/
├─ 2026-12/
│  ├─ 2026-12-17/   ← 23 张
│  └─ 2026-12-18/   ← 35 张
├─ 一年前/           ← 旧图，保持原样，暂不整理
└─ 索引/             ← 数据库、CSV、缩略图缓存
```

- 月份是大文件夹（`YYYY-MM`），里面是每天的小文件夹（`YYYY-MM-DD`）；按文件修改时间（= 生成时间）归档。
- 当前 `output` 根目录原有的 58 张已归入上面两个日期目录；根目录不再直接放图片。
- **以后新生成的图片自动进入** `output/YYYY-MM/YYYY-MM-DD/`，不需要手动整理。
- 自动归档器：`auto_date_folders.py`；由 ComfyUI 自定义节点 `custom_nodes\comfyui_auto_date_folders` 在 ComfyUI 启动时自动拉起（当前也已手动运行）。移动后约 5 秒自动重建索引；单实例，重启 ComfyUI 不会重复。
- 只处理“还没在日期目录里”的图片；不动 `一年前/`、`索引/`、`selected/`、`exports/`、`rejected/`。
- 想关闭自动归档：把 `D:\AI\ComfyUI\ComfyUI\custom_nodes\comfyui_auto_date_folders` 改名/删除，并在任务管理器结束命令行含 `auto_date_folders.py` 的 `pythonw.exe`。

### 防重名锚点（2026-12-19 修复）

- **问题**：ComfyUI 的 `SaveImage` 只看 `output` 根目录计数。归档器把图移进日期目录后，下一次 SaveImage 又从 `_00001_` 开始；ComfyUI 历史/资产面板的多个任务因此都指向同一个逻辑文件名（如 3 次 `Anima_00001_.png`，真实文件在日期目录里是 `Anima_00001_.png`、`Anima_00001__1.png`、`Anima_00001__2.png`）；资产视角请求同一个 `/view` 三次 → 三张不同图显示成同一张。旧的 `/view` 兜底只是把 404 变成了“显示第一张”。
- **修复**：归档器移动图片时，在 `output` 根目录留下一个 0 字节、隐藏属性的 `<前缀>_<计数>_.anchor` 文件（例如 `Anima_00001_.anchor`）；它不是图片，图片库索引/画廊/日期归档器都忽略它，但 ComfyUI 的 `SaveImage` 计数会看到它，下一次自动写成 `Anima_00002_`，历史文件名唯一，资产视角就能分别显示。日期文件夹、图片库完全不受影响。
- 启动归档器时会按日期目录里已有图片自动补 anchor（静态前缀），所以已归档的 `Anima` 下一次会从 `00002` 继续；时间戳前缀（如 `Krea2-2ST-20261219…`）的 anchor 只保留 6 小时，用于同一轮里两个 SaveImage 防撞。
- **不要手动删 `output` 根目录里的 `.anchor` 文件**；如果删了，重启归档器（`auto_date_folders.py`）会自动从日期目录补回来。
- 旧的三条同名 Anima 历史记录无法逐条对应到 `__1`/`__2`，已从 ComfyUI 历史中清除；三张真实图片仍在 `2026-12/2026-12-19/` 和图片库里（不同 Seed：755918130909406 / 804491348443134 / 382013372353464），以后新生成的 Anima 会正常显示为不同缩略图。

## 文件与数据

| 路径 | 说明 |
|---|---|
| `output\索引\index.sqlite` | 主数据库（画廊读写；手工字段在这里） |
| `output\索引\index.csv` | 同一份索引的 CSV（UTF-8 BOM，可用 Excel 打开） |
| `output\索引\thumbs\` | 缩略图缓存（可删，会自动重建） |
| `image_manager\auto_date_folders.py` | 自动把新图按 月/日 归档 + 自动重建索引 |
| `image_manager\auto_date.log` | 自动归档日志 |
| `D:\AI\ComfyUI\ComfyUI\custom_nodes\comfyui_auto_date_folders\` | ComfyUI 启动时拉起归档器的自定义节点 |
| `image_manager\index_output.py` | 扫描 PNG 元数据 → SQLite/CSV |
| `image_manager\gallery_server.py` | 本地画廊服务器（127.0.0.1:8765） |
| `image_manager\gallery_app.py` | 桌面应用入口（pywebview 窗口；无浏览器） |
| `image_manager\gallery.html` | 画廊界面 |
| `image_manager\启动图片库.vbs` | 启动桌面应用（快捷方式指向它） |
| `image_manager\启动图片库（浏览器）.vbs` | 备用：用浏览器打开 |
| `image_manager\webview_data\` | 桌面应用本地存储（记住“自动下一张”等设置） |
| `image_manager\app.log` | 应用运行日志（排查启动问题用） |
| `image_manager\重建索引.bat` | 手动重建索引 |
| `image_manager\切图结果\` | ✂ 切图工具的输出文件夹（每次一个子文件夹，含左半/右半/原图三张） |
| `image_manager\legacy_backup\` | 旧 pywebview 钩子备份（已停用） |
| `loras_tools\` | 下载脚本、旧 LoRA 备份 |

## 自动提取的信息（来自 PNG 内嵌 prompt/workflow）

- 底模（CheckpointLoaderSimple / UNETLoader / Efficient Loader 等）
- LoRA 及权重（LoraLoader、rgthree Lora Loader Stack、FantasticLoraLoaderMulti 的 lora_data 等）
- 正向/负向提示词（采样器 positive/negative、CLIPTextEncode、StringConcatenate、ConditioningZeroOut 等）
- Seed / Steps / CFG / 采样器 / 调度器 / 尺寸 / 时间 / 文件夹 / 文件大小

当前 1581 张图里：约 1502 张有元数据，1306 张解析出正向词，855 张有 LoRA 记录，1491 张识别出底模。空白底模主要是无元数据的旧图/截图。

## 建议的工作流

1. ComfyUI 继续往 `output` 生成（以后可把 SaveImage 前缀设成 `inbox/%date:yyyy-MM%/项目名`，画廊同样能扫到）
2. 在画廊里 30 秒过一遍：打星 → 标 精选/废片 → 填项目、角色、标签
3. 需要交付时从 `精选` 里导出到 `exports/`
4. 每月点一次“重新扫描新图”；手工字段不会丢

## 注意

- **扫描会跳过 `output\索引\` 目录**（数据库、CSV、缩略图缓存都在里面），不会把缩略图当成图片；缩略图缓存可以放心保留。
- 画廊只读图片，不会移动/删除/改名任何图片；“打开所在文件夹”只是打开资源管理器。
- 手工字段按路径匹配，文件被移动/改名时按 sha256 匹配继承；数据库里删行不会删图片。
- 缩略图/大图通过本地服务读取；不要删 `output\索引\index.sqlite`（删了会丢手工分类，但图片还在；重建索引后手工分类会丢）。

## 与 ComfyUI 预览兼容（日期归档补丁）

**现象**：日期归档器把 `output/<filename>` 移到 `output/YYYY-MM/YYYY-MM-DD/` 后，ComfyUI 的历史/「输出·资产」面板仍按旧路径请求 `/view?filename=...&type=output&subfolder=` → 404 → 显示“图像预览失败”。

**修复**：已给 `D:\AI\ComfyUI\ComfyUI\server.py` 的 `/view` 打补丁：精确路径不存在时，按文件名在 output（或 input/temp）根目录下递归查找（限制在根目录内，安全），找到日期目录里的文件后照常返回/生成缩略图。

- 脚本：`patch_comfyui_view_fallback.py`（可重复运行；已打过会提示）
- 备份：`D:\AI\ComfyUI\ComfyUI\server.py.huishi.bak`
- **需要重启 ComfyUI 才生效**；ComfyUI 更新后如果预览又坏，重新运行一次脚本再重启即可。
- 不改动图片、不改日期目录结构；旧图与新图都适用。
