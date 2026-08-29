"""交互校准：用户用鼠标点击关键位置，自动生成 calibration.json。

流程（对应需求）：
  ① 点击左侧职位列表的左上角
  ② 点击左侧职位列表的右下角            -> 得到左侧显示区域
  ③ 点击列表中的第一个职位
  ④ 点击列表中的第二个职位（相邻）      -> 行高 = 两者距离；每屏条数 = 区域高度 ÷ 行高
  ⑤ 点击列表中一个空位置               -> 记录备用（useless_pos，当前爬取流程未使用）
  ⑥ 点击右侧详细信息区域的左上角
  ⑦ 点击右侧详细信息区域的右下角        -> 得到右侧显示区域
  ⑧ 点击退出/返回按钮的位置             -> 爬完一条后程序自动点它

生成的 calibration.json 与 config.json 分开保存，重跑校准会覆盖。
"""
import json
import threading
import time
from pathlib import Path

import pyautogui
from pynput import keyboard, mouse

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def ask_click(prompt, timeout=120):
    """等待用户确认一个屏幕位置，返回该点屏幕坐标 (x, y)。

    两种确认方式，任一即可：
      A. 移动鼠标到目标处，点击【鼠标左键】-> 以点击位置为准
      B. 把鼠标停在目标处，按【空格键】-> 以鼠标当前位置为准
    等待期间每 5 秒打印一次鼠标实时位置；超时后询问继续等还是取消。
    """
    print(f"\n👉 {prompt}")
    print("   方式A: 移动鼠标到目标位置，点击【鼠标左键】")
    print("   方式B: 把鼠标停在目标位置，按【空格键】（以鼠标当前位置为准）")
    print(f"   每 5 秒显示一次鼠标位置；{timeout} 秒没确认会询问是否继续")

    result = {}
    got = threading.Event()

    def on_click(x, y, button, pressed):
        if pressed and button == mouse.Button.left:
            result["xy"] = (x, y)
            got.set()
        return True  # 没确认前一直监听

    def on_press(key):
        try:
            char = key.char
        except AttributeError:
            char = None
        if char == " " or key in (keyboard.Key.space, keyboard.Key.enter):
            result["xy"] = pyautogui.position()
            got.set()
            return False
        return True

    with mouse.Listener(on_click=on_click) as ml, \
         keyboard.Listener(on_press=on_press) as kl:
        deadline = time.time() + timeout
        while not got.is_set():
            if got.wait(5):
                break
            print(f"   当前鼠标位置: {pyautogui.position()}")
            if time.time() >= deadline:
                ans = input("   等待超时：输入 y 继续等，输入其他任意键取消校准: ").strip().lower()
                if ans not in ("y", "yes"):
                    raise RuntimeError("校准被用户取消")
                deadline = time.time() + timeout
    return result["xy"]


def _area(tl, br):
    """左上角+右下角 -> (left, top, width, height)"""
    return [tl[0], tl[1], br[0] - tl[0], br[1] - tl[1]]


def calibrate(cfg):
    print("程序不会自动激活微信窗口。请手动打开微信并进入小飞手俱乐部职位列表页，")
    print("把窗口切到最前面、调整好位置后，按 Enter 键开始校准...")
    input()
    print("下面按提示依次点击屏幕位置：")

    # ① ② 左侧显示区域
    left_tl = ask_click("① 请点击左侧【职位列表】的左上角")
    left_br = ask_click("② 请点击左侧【职位列表】的右下角")
    left_area = _area(left_tl, left_br)
    left_center_x = (left_tl[0] + left_br[0]) // 2

    # ③ ④ 点相邻两个职位 -> 行高 = 两者距离，每屏条数 = 区域高度 ÷ 行高
    first_item_pos = ask_click("③ 请点击列表中【第一个】职位（点条目中间位置）")
    second_item_pos = ask_click("④ 请点击列表中【第二个】职位（紧挨着的下一条）")

    row_height = second_item_pos[1] - first_item_pos[1]
    if row_height <= 0:
        raise RuntimeError("两次点击的 y 坐标相同，请确保点的是相邻的两个职位，重新校准")
    n_items = max(1, round((left_br[1] - left_tl[1]) / row_height))   # 一屏条数
    print(f"  行高 {row_height}px，当前屏约 {n_items} 个职位")

    # ⑤ 空位置（备用，仅记录）
    useless_pos = ask_click("⑤ 请点击列表中一个【空位置】（目前只记录备用）")

    # ⑥ ⑦ 右侧显示区域
    right_tl = ask_click("⑥ 请点击右侧【详细信息区域】的左上角")
    right_br = ask_click("⑦ 请点击右侧【详细信息区域】的右下角")
    right_area = _area(right_tl, right_br)

    # ⑧ 退出按钮
    exit_pos = ask_click("⑧ 请点击【退出/返回】按钮的位置（爬完一条后程序会自动点它）")

    cal = {
        "left_area": left_area,
        "left_center_x": left_center_x,
        "first_item": list(first_item_pos),
        "second_item": list(second_item_pos),
        "row_height": round(row_height, 1),
        "items_per_screen": n_items,
        "useless_pos": list(useless_pos),
        "right_area": right_area,
        "exit_pos": list(exit_pos),
    }
    out = PROJECT_ROOT / "calibration.json"
    out.write_text(json.dumps(cal, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n===== 校准完成，结果如下 =====")
    print(f"  左侧区域:     {cal['left_area']}")
    print(f"  行高:         {cal['row_height']} px")
    print(f"  每屏条数:     {cal['items_per_screen']}")
    print(f"  空位置(备用): {cal['useless_pos']}")
    print(f"  右侧区域:     {cal['right_area']}")
    print(f"  退出按钮:     {cal['exit_pos']}")
    print(f"已保存到 {out}")
    print("如果行高/每屏条数明显不对，可以手动编辑 calibration.json 修正。")
    return 0
