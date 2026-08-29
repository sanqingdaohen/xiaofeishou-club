"""OCR 封装：RapidOCR（onnxruntime 版，离线、CPU、中文效果好）。

把截图 -> 按阅读顺序排列的文字行列表。
"""
import numpy as np
from rapidocr_onnxruntime import RapidOCR

_engine = None


def get_engine():
    global _engine
    if _engine is None:
        # 首次调用会加载模型，约需 1~2 秒
        _engine = RapidOCR()
    return _engine


def ocr_lines(image):
    """识别图片中的文字，按从上到下、从左到右的顺序返回行列表。

    image: PIL Image。返回 list[str]，无文字时返回空列表。
    """
    result, _ = get_engine()(np.array(image))
    if not result:
        return []

    # result 每项为 [box, text, score]，box 是 4 个角的坐标（可能是 ndarray）
    items = []
    for box, text, *_ in result:
        if hasattr(box, "tolist"):
            box = box.tolist()
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        items.append((min(ys), min(xs), text))

    # 按行排阅读顺序：先按 y 分组（误差 12px 内视为同一行），行内按 x 排
    items.sort(key=lambda it: (round(it[0] / 12), it[1]))
    return [text for _, _, text in items]
