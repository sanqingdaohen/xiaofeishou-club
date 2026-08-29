"""区域解析与模板匹配。

config.json 里的区域坐标一律是【相对微信窗口左上角】的偏移，
运行时根据窗口当前位置实时换算成屏幕绝对坐标 —— 窗口被移动过也不会错位。
"""
import cv2
import numpy as np
from PIL import Image

from . import platform


def resolve_region(win, rel_region):
    """相对窗口的区域 -> 屏幕绝对坐标区域 (left, top, w, h)"""
    wx, wy, _, _ = platform.window_rect(win)
    x, y, w, h = rel_region
    return (wx + x, wy + y, w, h)


def shot_region(win, rel_region):
    """截取窗口内某个相对区域的图（已自动换算绝对坐标）"""
    return platform.screenshot(resolve_region(win, rel_region))


def find_template(screen_img, template_path, threshold=0.8):
    """在截图中找模板图（如“加载更多”按钮、某个图标），返回中心点 (x, y)。

    找不到返回 None。用于代替写死的坐标：图标在界面上移动也能找到。
    模板图放在 templates/ 目录，用截图工具从校准图里抠出来保存为 PNG 即可。
    """
    tpl = cv2.imread(str(template_path))
    if tpl is None:
        raise FileNotFoundError(f"模板图片不存在: {template_path}")
    screen = cv2.cvtColor(np.array(screen_img), cv2.COLOR_RGB2BGR)
    if tpl.shape[0] > screen.shape[0] or tpl.shape[1] > screen.shape[1]:
        return None
    res = cv2.matchTemplate(screen, tpl, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    if max_val < threshold:
        return None
    h, w = tpl.shape[:2]
    return (max_loc[0] + w // 2, max_loc[1] + h // 2)
