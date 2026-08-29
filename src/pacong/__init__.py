"""pacong — 小飞手俱乐部小程序爬虫（模拟鼠标 + 截图 + OCR）。

工作方式（对应需求）：
  1. --calibrate 交互校准：用户点鼠标确定 左侧职位列表 / 右侧详情区域 / 退出按钮 的位置，
     程序自动算出每个职位的行高和每屏条数，存进 calibration.json
  2. 爬取：按行高逐个点击左侧职位 -> 右侧出详情 -> 按住 ↓ 滚动并连续截图，
     OCR 只用来做两件事：
       ① 检测右侧详情是否出现「退出关键字」——出现立即停止滚动
       ② 左侧列表翻屏后检测职位是否重复——连续几屏一样判定已到尽头，结束程序
     每条职位的截图纵向拼接成一张长图存到 data/items/，供后续 AI 解析。

运行方式:
    uv run pacong --calibrate         # ① 交互校准（约点 7 次鼠标）
    uv run pacong                     # ② 爬取
    uv run pacong --max-items 100     # 限制最多爬多少条
    uv run pacong --extract           # ③ AI 解析：调用 API 提取职位信息 -> data/items.json
"""
import argparse
import json
import random
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

from . import calibrate, platform
from .ocr import ocr_lines

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_json(name):
    p = PROJECT_ROOT / name
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RuntimeError(f"找不到配置文件: {p}")
    except json.JSONDecodeError as e:
        raise RuntimeError(f"配置文件解析失败: {p}: {e}")


def _row_hashes(arr):
    """每行算一个 8 字节哈希，用于快速精确对齐"""
    import hashlib
    return np.array(
        [int.from_bytes(hashlib.md5(r.tobytes()).digest()[:8], "big") for r in arr],
        dtype=np.uint64,
    )


def _find_overlap(prev, cur, threshold=15):
    """找 cur 顶部与 prev 底部的重叠行数 k（用于拼接去重）。

    滚动后画面整体上移：cur = prev 上移 d 行，重叠行数 k = 帧高 - d。
    用「逐行哈希」全量扫描找最对齐的 d（1px 精度，不会漏掉精确对齐点），
    要求 95% 的行哈希一致且像素均差低于阈值（容忍滚动条边缘等少数行
    的细微差异），找到后返回 k；两帧无重叠时返回 0。
    """
    pa = np.array(prev)
    ca = np.array(cur)
    h = min(pa.shape[0], ca.shape[0])
    w = 120  # 比较窗口行数

    ha = _row_hashes(pa)
    hb = _row_hashes(ca)
    best_d, best_matches = 0, -1
    for d in range(0, h - w):
        matches = int((ha[d:d + w] == hb[:w]).sum())
        if matches > best_matches:
            best_matches, best_d = matches, d

    if best_matches < w * 0.95:
        return 0  # 没有足够多的行对上 -> 两帧之间缺内容

    # 像素级验证：确认对齐位置真的相似（不是哈希巧合）
    if np.abs(pa[best_d:best_d + w].astype(int) - ca[:w].astype(int)).mean() > threshold:
        return 0
    # 二次验证：再往后的窗口也应对齐
    if best_d + 2 * w <= h:
        diff2 = np.abs(
            pa[best_d + w:best_d + 2 * w].astype(int) - ca[w:2 * w].astype(int)
        ).mean()
        if diff2 > threshold * 2:
            return 0
    return h - best_d


def _stitch(frames):
    """把多帧纵向拼接成一张长图，自动裁掉相邻帧的重叠部分，保证没有重复内容"""
    if not frames:
        return None
    canvas = np.array(frames[0])
    prev = frames[0]
    for cur in frames[1:]:
        k = _find_overlap(prev, cur)
        part = np.array(cur)[k:]          # 裁掉与上一帧重叠的顶部 k 行
        if k == 0:
            print("  ⚠ 相邻两帧没找到重叠（滚动量超过一屏？），拼接可能缺内容")
        canvas = np.vstack([canvas, part])
        prev = cur
    return Image.fromarray(canvas)


def _has_keyword(image, keywords):
    """OCR 单帧，只判断是否出现退出关键字（不收集文字）"""
    if not keywords:
        return False
    lines = ocr_lines(image)
    return any(any(kw in line for kw in keywords) for line in lines)


def _left_signature(cal):
    """OCR 左侧列表区域，返回内容签名；没识别到文字返回 None"""
    x, y, w, h = cal["left_area"]
    lines = ocr_lines(platform.screenshot((x, y, w, h)))
    if not lines:
        return None
    return "\n".join(lines)


def _save_item(cfg, idx, stitched):
    """把拼接好的长图存到 data/items/item_XXX.png"""
    outdir = PROJECT_ROOT / cfg["output_dir"]
    outdir.mkdir(parents=True, exist_ok=True)
    stitched.save(outdir / f"item_{idx:03d}.png")
    print(f"  已保存 item_{idx:03d}.png")


def _capture_detail(cfg, cal, idx, first_frame):
    """详情采集：每步按 ↓ 若干次 -> 截图 -> OCR 查关键字 -> 重叠去重拼接。

    停止条件（谁先到都行）：
      ① 检测到 detail.exit_keywords 关键字
      ② 连续几步画面完全不变（滚动到底）
      ③ 超过 max_steps 步（防卡死）
    输出: data/items/item_XXX.png（拼接长图，无重复内容）
    """
    x, y, w, h = cal["right_area"]
    region = (x, y, w, h)
    d = cfg["detail"]

    frames = [first_frame]

    # 首帧就含关键字 -> 不用滚动，直接保存
    if _has_keyword(first_frame, d["exit_keywords"]):
        print("    首帧即命中关键字，无需滚动")
        _save_item(cfg, idx, _stitch(frames))
        return

    stall = 0  # 连续几步画面完全一样 = 滚动到底
    for step in range(1, d.get("max_steps", 40) + 1):
        # 按 ↓ 键固定次数（绕过全局停顿，按键间留 interval 让小程序跟上），等画面稳定再截图
        platform.press_key_fast(
            "down", d.get("scroll_presses", 8), interval=d.get("press_interval", 0.08)
        )
        time.sleep(d.get("settle_sec", 0.3))

        frame = platform.screenshot(region)
        if np.array_equal(np.array(frame), np.array(frames[-1])):
            stall += 1
            if stall >= d.get("stall_steps", 2):
                print("    滚动到底（画面不再变化），停止")
                break
            continue
        stall = 0
        frames.append(frame)

        if _has_keyword(frame, d["exit_keywords"]):
            print(f"    第 {step} 步命中关键字，停止滚动")
            break

    _save_item(cfg, idx, _stitch(frames))


def _fmt_dur(sec):
    """把秒数格式化成「X分X秒」/「X小时X分X秒」"""
    sec = round(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}小时{m}分{s}秒"
    if m:
        return f"{m}分{s}秒"
    return f"{s}秒"


def crawl(cfg):
    cal = load_json("calibration.json")
    print(f"行高 {cal['row_height']}px，每屏 {cal['items_per_screen']} 条，目标 {cfg['max_items']} 条")
    print("=" * 44)
    print("请把微信窗口切换到最前面并调整好位置（程序不会自动激活窗口），")
    print("确认就绪后按 Enter 键开始采集...")
    input()  # 等用户按 Enter 才开始
    print("开始采集！")
    t0 = time.perf_counter()  # 从真正开始采集起计时

    done = 0
    last_detail = None       # 上一个职位的右侧首帧（防列表没翻动导致重复点击）
    last_left_sig = None     # 上一屏左侧列表的 OCR 签名
    same_screens = 0         # 连续相同的屏数（=1 表示和上一屏一样）

    while done < cfg["max_items"]:
        for i in range(cal["items_per_screen"]):
            if done >= cfg["max_items"]:
                break

            y = cal["first_item"][1] + i * cal["row_height"]
            if y > cal["left_area"][3]:
                y = cal["left_area"][3] - 10
            platform.click(cal["left_center_x"], y)
            # 等详情页图片加载完再截图比对（避免加载中的画面被误判成重复）
            time.sleep(cfg.get("click_settle_sec", 1.0))

            x, y0, w, h = cal["right_area"]
            region = (x, y0, w, h)
            first = platform.screenshot(region)
            if last_detail is not None and np.array_equal(np.array(first), np.array(last_detail)):
                # 重复 = 列表没翻动：不滚右侧，直接点下一个职位
                print(f"  [{done + 1}] 右侧与上一条完全相同（列表可能没翻动），跳过 -> 点击下一个职位")
                continue
            last_detail = first

            print(f"[条目 {done + 1}] 点击职位 -> 滚动采集右侧详情...")
            _capture_detail(cfg, cal, done, first)

            platform.click(*cal["exit_pos"])
            time.sleep(cfg.get("exit_settle_sec", 0.5))
            done += 1

        # 已到目标数量，直接结束（不需要再翻屏）
        if done >= cfg["max_items"]:
            break

        # 左侧列表翻一屏：点空白处聚焦 -> 随机按 ↓ 14/15 下 -> OCR 判断是否已到尽头
        ls = cfg["left_scroll"]
        platform.click(*cal["useless_pos"])   # 点空白位置，让左列表获得焦点
        time.sleep(0.3)
        sp = ls.get("presses", [18, 19])
        n_presses = random.randint(*sp) if isinstance(sp, (list, tuple)) else sp
        platform.press_key_fast("down", n_presses)   # 随机翻屏量
        time.sleep(ls["interval_sec"])

        sig = _left_signature(cal)
        if sig and sig == last_left_sig:
            same_screens += 1
            print(f"左侧列表连续 {same_screens + 1} 屏职位相同")
            if same_screens >= cfg.get("left_stall_limit", 2):
                print("列表已到尽头，结束程序。")
                break
        else:
            same_screens = 0
            last_left_sig = sig

    print(f"完成：共处理 {done} 条，图片在 {cfg['output_dir']}/")
    print(f"总用时：{_fmt_dur(time.perf_counter() - t0)}")


def main():
    parser = argparse.ArgumentParser(description="小飞手俱乐部小程序爬虫（模拟鼠标+截图+OCR）")
    parser.add_argument("--calibrate", action="store_true", help="交互校准：点鼠标确定区域坐标")
    parser.add_argument("--max-items", type=int, default=None, help="最多爬多少条（覆盖 config）")
    parser.add_argument("--output-dir", default=None, help="输出目录（覆盖 config）")
    parser.add_argument("--extract", action="store_true",
                        help="AI 解析：调用 API 提取 data/items/ 图片中的职位信息，写入 data/items.json")
    args = parser.parse_args()

    cfg = load_json("config.json")
    if args.max_items:
        cfg["max_items"] = args.max_items
    if args.output_dir:
        cfg["output_dir"] = args.output_dir

    if args.extract:
        from .extract import extract_all
        try:
            extract_all(cfg)
        except RuntimeError as e:
            print(f"错误: {e}", file=sys.stderr)
            return 1
        return 0

    cal_path = PROJECT_ROOT / "calibration.json"

    if args.calibrate:
        # 显式要求校准：只校准，不自动爬（用于窗口布局变了重跑）
        return calibrate.calibrate(cfg)

    if not cal_path.exists():
        # 还没有位置文件 -> 先交互校准记录位置，校准完自动继续爬
        print("未找到位置文件 calibration.json，先进行交互校准（点击记录位置）...")
        calibrate.calibrate(cfg)

    crawl(cfg)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as e:
        print(f"错误: {e}", file=sys.stderr)
        sys.exit(1)
