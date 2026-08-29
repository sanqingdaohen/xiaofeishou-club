"""AI 解析：调用 OpenAI 兼容的多模态 API，识别职位截图中的文字并提取结构化职位信息。

流程（对应需求）：
  1. 逐张处理 data/items/item_XXX.png
  2. 每次 API 调用之间停 1 秒（interval_sec，可配）
  3. 单次调用失败 -> 停 1 秒后重试，最多重试 3 次（max_retries，可配）
  4. 重试 3 次仍失败 -> 该条记为 null，继续下一条
  5. 全部处理完写入 data/items.json（与 item_XXX.png 同序的 JSON 数组）

API 配置在 config.json 的 "api" 段：
  base_url    OpenAI 兼容接口地址（如通义千问 compatible-mode / 智谱 / SiliconFlow 等）
  api_key_env 从环境变量读 key（推荐），也可直接用 api_key 字段
  model       视觉模型名（如 qwen-vl-plus / glm-4v / Qwen2.5-VL-72B 等）
"""
import base64
import io
import json
import os
import re
import time
from pathlib import Path

import requests
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# 提取用的提示词：要求模型按固定 JSON 格式输出（与示例格式一致）
_EXTRACT_PROMPT = """你是一个职位信息提取助手。图片是微信小程序「小飞手俱乐部」中的一条职位详情截图。
请识别图片中的所有文字，并严格按照下面的 JSON 格式输出该职位的完整信息。
只输出 JSON 本身，不要输出任何解释，不要用 ```json 代码块包裹：

{
  "source": "小飞手俱乐部",
  "city": "上海-闵行",
  "job_title": "航空仿真工程师",
  "company": "上海卡索航空科技有限公司",
  "salary": "10k-15k",
  "salary_min_k": 10.0,
  "salary_max_k": 15.0,
  "experience": "1-3年",
  "education": "本科",
  "job_location": "上海-闵行",
  "job_desc": "熟悉空气动力学知识。了解军事仿真相关技术。熟悉glstudio scade afsim flsim 等仿真软件优先。"
}

字段说明：
- source：固定填「小飞手俱乐部」
- city：城市，如「上海-闵行」；job_location：工作地点，与 city 相同或按图片填写
- salary：图片中的原始薪资文本；salary_min_k / salary_max_k：薪资下限/上限（单位：千元/月），
  从 salary 解析成数字（如 10k-15k -> 10.0 / 15.0）；无法确定时填 null（如「面议」）
- experience：经验要求，如「1-3年」；education：学历要求，如「本科」
- job_desc：职位描述原文，合并成一段话
- 图片中没有的信息填 null，不要编造"""

_JOB_FIELDS = [
    "source", "city", "job_title", "company", "salary",
    "salary_min_k", "salary_max_k", "experience", "education",
    "job_location", "job_desc",
]


def resolve_api_key(api):
    """优先从环境变量读 key（api_key_env），否则用配置里的 api_key"""
    env = api.get("api_key_env")
    if env and os.environ.get(env):
        return os.environ[env]
    return api.get("api_key")


def _encode_image(image):
    """PIL Image -> base64 JPEG data URL（JPEG 比 PNG 小很多，适合发 API）"""
    if image.mode != "RGB":
        image = image.convert("RGB")
    # 拼接长图可能超高，超过模型支持的最大边长就等比缩小
    max_side = 8192
    if max(image.size) > max_side:
        scale = max_side / max(image.size)
        image = image.resize(
            (round(image.width * scale), round(image.height * scale))
        )
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def _call_api(api, image, prompt):
    """调用一次 OpenAI 兼容 chat/completions 接口，返回模型输出文本。

    失败（网络错误/超时/非 200）抛异常，由上层决定重试。
    """
    url = api["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api['api_key']}"}
    messages = [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": _encode_image(image)}},
    ]}]
    body = {
        "model": api["model"],
        "messages": messages,
        "temperature": 0,
    }
    if api.get("json_mode", True):
        body["response_format"] = {"type": "json_object"}

    timeout = api.get("timeout_sec", 60)
    resp = requests.post(url, headers=headers, json=body, timeout=timeout)
    if resp.status_code == 400 and "response_format" in body:
        # 部分模型/网关不支持 json_object 模式，去掉后原样再试一次（不算重试次数）
        body.pop("response_format")
        resp = requests.post(url, headers=headers, json=body, timeout=timeout)
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")

    content = resp.json()["choices"][0]["message"]["content"]
    if isinstance(content, list):  # 个别模型以分段列表返回
        content = "".join(part.get("text", "") for part in content)
    return content


def _to_float(v):
    """把模型输出的薪资数字规整成 float；解析不了返回 None"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip())
    except ValueError:
        return None


def _parse_result(text):
    """解析模型输出：剥掉代码块/前后说明文字，校验字段，薪资数字转 float。

    解析失败或关键字段缺失抛异常 -> 按失败处理，触发重试。
    """
    text = text.strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")  # 有的模型会在 JSON 前后夹带说明
    if start != -1 and end > start:
        text = text[start:end + 1]
    item = json.loads(text)

    out = {}
    for f in _JOB_FIELDS:
        v = item.get(f)
        if f in ("salary_min_k", "salary_max_k"):
            out[f] = _to_float(v)
        else:
            out[f] = v if isinstance(v, str) and v.strip() else None
    if not out["job_title"]:
        raise ValueError("输出缺少 job_title")
    return out


def extract_one(api, image):
    """识别一张图并提取职位信息；失败停 interval_sec 重试，最多重试 max_retries 次。

    全部失败返回 None（调用方记录为失败，不中断整个流程）。
    """
    max_retries = api.get("max_retries", 3)
    interval = api.get("interval_sec", 1.0)
    for attempt in range(max_retries + 1):  # 首次 + 最多 max_retries 次重试
        try:
            return _parse_result(_call_api(api, image, _EXTRACT_PROMPT))
        except Exception as e:
            if attempt < max_retries:
                print(f"    第 {attempt + 1} 次调用失败（{type(e).__name__}: {e}），停 {interval}s 后重试...")
                time.sleep(interval)
            else:
                print(f"    重试 {max_retries} 次仍失败（{type(e).__name__}: {e}），该条标记为失败")
    return None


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


def extract_all(cfg):
    """处理 output_dir 下所有截图，结果写入 data/items.json，返回结果列表"""
    api = cfg.get("api") or {}
    if not api.get("base_url") or not api.get("model"):
        raise RuntimeError("config.json 的 api 段未配置完整（需要 base_url 和 model）")
    api["api_key"] = resolve_api_key(api)
    if not api["api_key"]:
        raise RuntimeError(
            "未找到 API key：请在 config.json 的 api 段配置 api_key，"
            f"或设置环境变量 {api.get('api_key_env', '<api_key_env>')}"
        )

    outdir = PROJECT_ROOT / cfg["output_dir"]
    images = sorted(outdir.glob("*.png"))
    if not images:
        print(f"{outdir} 下没有图片，请先运行爬取。")
        return []

    interval = api.get("interval_sec", 1.0)
    print(f"共 {len(images)} 张图，逐张调用 API 提取职位信息"
          f"（调用间隔 {interval}s，失败最多重试 {api.get('max_retries', 3)} 次）")
    t0 = time.perf_counter()
    results = []
    for idx, path in enumerate(images):
        t_img = time.perf_counter()
        print(f"[{idx + 1}/{len(images)}] {path.name} ...")
        results.append(extract_one(api, Image.open(path)))
        print(f"    用时 {time.perf_counter() - t_img:.1f}s" + ("（失败）" if results[-1] is None else ""))
        if idx < len(images) - 1:  # 两次调用之间停 1s
            time.sleep(interval)

    out_path = PROJECT_ROOT / cfg.get("result_file", "data/items.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    failed = sum(1 for r in results if r is None)
    print(f"完成：成功 {len(results) - failed}/{len(results)}，失败 {failed}；结果已写入 {out_path}")
    print(f"总用时：{_fmt_dur(time.perf_counter() - t0)}")
    return results
