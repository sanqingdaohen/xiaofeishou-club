"""平台抽象层：窗口、鼠标、截图。

Windows / Linux(X11) 双平台通用。
唯一需要注意：Linux 必须是 X11 会话（Wayland 下 pyautogui 无法模拟鼠标），
且需要安装 wmctrl 或 xdotool（用于激活窗口）。
"""
import sys
import time
import subprocess

import pyautogui
import pywinctl as pwc
import mss
from PIL import Image

IS_LINUX = sys.platform.startswith("linux")
IS_WINDOWS = sys.platform == "win32"

# 安全设置：把鼠标甩到屏幕左上角可紧急终止程序
pyautogui.FAILSAFE = True
# 每次 pyautogui 操作之间的停顿（秒）。0.3 太保守，0.15 足够可靠且快一倍
pyautogui.PAUSE = 0.15


# ---------------------------------------------------------------- 窗口
def find_window(keywords):
    """按标题关键词查找微信窗口（跨平台），返回 pywinctl Window 对象"""
    for win in pwc.getAllWindows():
        title = win.title or ""
        if any(kw.lower() in title.lower() for kw in keywords) and win.isVisible:
            return win
    raise RuntimeError(f"未找到窗口，关键词: {keywords}（请确认微信已打开且小程序已展开）")


def activate_window(win):
    """激活/置顶窗口，避免点击和截图落到别的窗口上"""
    try:
        win.activate()
    except Exception:
        pass
    if IS_LINUX:
        # 部分 Linux 窗口管理器会阻止程序抢占焦点，用 xdotool 强制补一次
        try:
            subprocess.run(
                ["xdotool", "windowactivate", str(win.getHandle())],
                check=False, capture_output=True, timeout=5,
            )
        except Exception:
            pass
    time.sleep(0.6)  # 等窗口真正完成激活


def window_rect(win):
    """返回窗口在屏幕上的 (left, top, width, height)，物理像素"""
    return (win.left, win.top, win.width, win.height)


# ---------------------------------------------------------------- 鼠标
def click(x, y, button="left", clicks=1):
    pyautogui.click(x, y, button=button, clicks=clicks)


def scroll_at(x, y, amount):
    """先把鼠标移到 (x, y) 再滚动 —— 滚动事件发给鼠标悬停的窗口"""
    pyautogui.moveTo(x, y, duration=0.2)
    time.sleep(0.15)
    pyautogui.scroll(amount)


def type_text(text):
    pyautogui.typewrite(text)


def move_to(x, y):
    pyautogui.moveTo(x, y, duration=0.2)


def press(key):
    """按一下按键（keyDown+keyUp），连续调用模拟离散按键滚动"""
    pyautogui.press(key)


def press_key_fast(key, times, interval=0.02):
    """快速连续按键 N 次。

    临时关闭 pyautogui 的全局停顿（PAUSE=0.3），否则每次按键会多等 0.3 秒。
    连按完成后恢复原停顿，不影响其他操作的稳健性。
    """
    old_pause = pyautogui.PAUSE
    pyautogui.PAUSE = 0.0
    try:
        for _ in range(times):
            pyautogui.press(key)
            time.sleep(interval)
    finally:
        pyautogui.PAUSE = old_pause


# ---------------------------------------------------------------- 截图
def screenshot(region=None):
    """截取屏幕指定区域，region=(left, top, width, height)；不传则整屏。

    用 mss 而不是 PIL.ImageGrab：快得多，滚动翻页时不会拖慢节奏。
    """
    with mss.mss() as sct:
        if region:
            left, top, w, h = (int(v) for v in region)
            mon = {"left": left, "top": top, "width": w, "height": h}
        else:
            mon = sct.monitors[1]
        shot = sct.grab(mon)
        # mss 返回 BGRA 字节，转成 PIL RGB 图像
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
