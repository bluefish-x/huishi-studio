# -*- coding: utf-8 -*-
"""给 ComfyUI 的 /view 打补丁：output 图片被日期归档器移走后，历史/资产面板仍能预览。

背景：
  - 绘世日期归档器会把 output 图片移动到 output/YYYY-MM/YYYY-MM-DD/。
  - ComfyUI 历史记录里保存的路径是移动前的 output/<filename>（subfolder 为空）；
    ComfyUI 前端「输出/资产」面板会请求 /view?filename=<filename>&type=output&subfolder=  → 404
    → 出现“图像预览失败”。
  - 本补丁让 /view 在精确路径不存在时，按文件名在 output（或 input/temp）根目录下递归查找，
    找到日期目录里的文件后照常返回/生成缩略图。

用法（在 ComfyUI 更新后如果预览又坏了，重新运行一次）：
  python patch_comfyui_view_fallback.py
然后**重启 ComfyUI**。脚本可重复运行（已打过会提示）。
原文件备份：server.py.huishi.bak（首次打补丁时生成）。
"""
from pathlib import Path
import shutil
import sys

SERVER = Path(r"D:\AI\ComfyUI\ComfyUI\server.py")
MARKER = "# [Huishi date-folder view fallback]"
OLD = '''                    filename = os.path.basename(filename)
                    file = os.path.join(output_dir, filename)

                if os.path.isfile(file):'''
NEW = '''                    filename = os.path.basename(filename)
                    file = os.path.join(output_dir, filename)

                # [Huishi date-folder view fallback] 日期归档器会把 output 图片移到 YYYY-MM/YYYY-MM-DD/；
                # ComfyUI 历史/资产面板仍按保存时的 root 路径请求 /view，这里按文件名在对应根目录下递归兜底。
                if not os.path.isfile(file):
                    try:
                        _huishi_root = os.path.abspath(folder_paths.get_directory_by_type(request.rel_url.query.get("type", "output")) or output_dir)
                        _huishi_name = os.path.basename(file)
                        _huishi_hits = []
                        for _huishi_dp, _huishi_dn, _huishi_fns in os.walk(_huishi_root):
                            if _huishi_name in _huishi_fns:
                                _huishi_cand = os.path.join(_huishi_dp, _huishi_name)
                                if os.path.commonpath((os.path.abspath(_huishi_cand), _huishi_root)) == _huishi_root:
                                    _huishi_hits.append(_huishi_cand)
                        if _huishi_hits:
                            _huishi_hits.sort(key=os.path.getmtime, reverse=True)
                            file = _huishi_hits[0]
                    except Exception:
                        pass

                if os.path.isfile(file):'''


def main():
    if not SERVER.exists():
        print("找不到 ComfyUI server.py：", SERVER)
        return 1
    src = SERVER.read_text(encoding="utf-8")
    if MARKER in src:
        print("已打过补丁，无需重复。若预览仍失败，请重启 ComfyUI。")
        return 0
    if OLD not in src:
        print("未匹配到 /view 目标代码（ComfyUI 版本可能已变化）；请把本脚本发给助手更新。")
        return 2
    bak = SERVER.with_name("server.py.huishi.bak")
    if not bak.exists():
        shutil.copyfile(SERVER, bak)
    SERVER.write_text(src.replace(OLD, NEW, 1), encoding="utf-8")
    print("已打补丁；请重启 ComfyUI 使 /view 兜底生效。备份：", bak)
    return 0


if __name__ == "__main__":
    sys.exit(main())
