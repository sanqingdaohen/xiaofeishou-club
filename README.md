# pacong — 小飞手俱乐部小程序爬虫（模拟鼠标 + 截图 + OCR）

思路：不逆向小程序，而是像人一样操作微信客户端 —— 鼠标点击职位列表 → 右侧出详情 → 按住 ↓ 滚动截图 → 检测到结束关键字就停 → 长图拼接，后续再用 AI 解析长图里的关键信息。

**Linux / Windows 双平台可用**，平台差异全部封装在 `src/pacong/platform.py` 里。

## 目录结构

```
src/pacong/
├── __init__.py   # 入口：爬取主流程（点击职位、按住↓滚动、截图拼接、尽头检测）
├── calibrate.py  # 交互校准：点鼠标确定区域坐标，自动算行高/每屏条数
├── platform.py   # ★ 平台抽象层：窗口激活、鼠标、键盘、截图
├── capture.py    # 区域换算、模板匹配（备用）
├── ocr.py        # RapidOCR 封装：截图 -> 文字行
└── extract.py    # AI 解析：调用 OpenAI 兼容多模态 API，把截图 -> 结构化职位 JSON
config.json       # 爬取参数 + api 配置（关键字、时长、数量上限、API 地址/模型/重试）
calibration.json  # 校准结果（--calibrate 自动生成，坐标全在这里）
```

## 环境要求

| 平台 | 要求 |
|---|---|
| Linux | **X11 会话**（Wayland 下无法模拟鼠标）；安装 `wmctrl` 和 `xdotool`（`sudo apt install wmctrl xdotool`）；微信 Linux 客户端 4.0+（才支持小程序） |
| Windows | 无额外要求（建议显示缩放设为 100%） |

## 安装

```bash
uv sync   # 需先装 uv；网络慢见下方清华镜像配置
```

## 使用（两步）

### ① 校准（每次窗口布局变了就重跑一次）

直接 `uv run pacong` 时，若发现没有 `calibration.json`，**会自动先进入校准**，点完鼠标记录好位置再自动继续爬取。

也可以显式只校准（布局变了重跑时用）：

```bash
uv run pacong --calibrate
```

按提示依次点击 7 个位置：
- 左侧职位列表的**左上角**、**右下角**
- 列表中**最上面**一个职位、**最下面**一个职位（程序用 OCR 数行数，自动算出行高和每屏条数）
- 右侧详情区域的**左上角**、**右下角**
- **退出/返回**按钮的位置（爬完一条后程序自动点它）

结果自动存到 `calibration.json`。若算出的行高/条数不对，可手动改该文件。

### ② 爬取

```bash
uv run pacong --max-items 100
```

流程：
1. 按行高逐个点击左侧职位 → 右侧出详情
2. 详情滚动采用**离散步进**：每步按 ↓ 键 `scroll_presses` 次（默认 8）→ 截图 → OCR 查关键字；
   **OCR 只做两件事**：
   - 检测右侧是否出现 `detail.exit_keywords` 关键字 → 出现立即停止滚动
   - 左侧列表每翻一屏 OCR 一次 → 连续几屏职位一样 → 判定到尽头，立即结束程序
3. 拼接时**自动检测相邻帧的重叠区并裁掉**，保证长图没有重复内容
4. 点退出按钮 → 下一条
5. 每条保存为 `data/items/item_000.png` — 去重拼接的长图（给 AI 解析用）

### ③ AI 解析职位信息

```bash
uv run pacong --extract
```

对 `data/items/` 下每张长图调用一次多模态 API，识别文字并提取职位信息，结果写入 `data/items.json`（与图片同序的 JSON 数组，失败条目为 `null`）：

- 每次调用间隔 `interval_sec`（默认 1 秒）
- 调用失败 -> 停 `interval_sec` 秒重试，最多重试 `max_retries` 次（默认 3）；仍失败则记为 `null`，不中断后续
- 每条输出格式固定为：

```json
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
```

需要先在 `config.json` 的 `api` 段配好接口（OpenAI 兼容格式，通义千问/智谱/SiliconFlow 等均可）：

```jsonc
"api": {
  "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",  // 换成你的接口地址
  "api_key_env": "DASHSCOPE_API_KEY",  // 从环境变量读 key（推荐），也可直接写 api_key 字段
  "model": "qwen-vl-plus",             // 换成支持图片的模型名
  "timeout_sec": 60,
  "interval_sec": 1.0,                 // 两次调用间隔（秒）
  "max_retries": 3,                    // 失败最多重试次数
  "json_mode": true                    // 是否用 response_format=json_object（不支持会自动降级）
}
```

翻屏方式：一屏点完后，**点击左侧列表的空白处（校准时的 useless_pos，让列表获得焦点）→ 按 ↓ 键 16 下 → OCR 左侧列表**，若与上一屏内容相同，立即结束程序（列表已到尽头）。

一屏点完，左列表自动向下翻一屏继续；达到 `max_items` 也停止。

## config.json 说明

```jsonc
{
  "window_keywords": ["微信", "WeChat"],    // 窗口标题关键词
  "max_items": 50,                           // 最多爬多少条
  "click_settle_sec": 0.6,                   // 点职位后等详情加载的时间（秒）
  "exit_settle_sec": 0.5,                    // 点退出按钮后等关闭的时间（秒）
  "detail": {
    "exit_keywords": ["小飞手俱乐部安全提示", "安全提示"],  // ★ 右侧滚动到这些字就停（换成你数据的结束标记）
    "scroll_presses": 8,                     // 每步按 ↓ 的次数
    "press_interval": 0.08,                  // 按键间隔（秒）
    "settle_sec": 0.3,                       // 每步按键后等画面稳定的时间（秒）
    "max_steps": 40,                         // 最多滚动步数（防卡死）
    "stall_steps": 2                         // 连续几步画面完全一样 = 滚动到底，停止
  },
  "left_scroll": { "presses": [14, 15], "interval_sec": 0.6 },  // 翻屏：点空白处聚焦 + 随机按 ↓ 14/15 下
  "left_stall_limit": 1,                     // OCR 发现与上一屏相同即判定到头，立刻退出
  "output_dir": "data/items"
}
```

> 想更快可调小 `click_settle_sec` / `exit_settle_sec` / `left_scroll.interval_sec`；出现「详情没加载就截图」或「点击失灵」再适当调大。

**`exit_keywords` 一定要改**：换成你的详情页结尾会出现的关键词（比如「以上信息」「END」「共 X 条」之类），检测到后立即停止滚动。不填的话只能靠「画面不再变化」判断，每条约多花十几秒。

## 常见问题

- **Linux 下滚轮/按键无效**：确认 X11 会话（`echo $XDG_SESSION_TYPE` 应为 `x11`）；指针必须在微信窗口上方。
- **找不到窗口**：确认微信已打开、小程序页面已展开，窗口标题包含「微信」。
- **OCR 首次加载慢**：RapidOCR 首次调用要加载模型，约 1~2 秒，属正常现象。
- **校准时机**：微信窗口位置、大小变了就重新 `--calibrate`；小程序列表重新进入（布局重排）也建议重跑。
- **一直爬不到头**：检查 `left_stall_limit`（列表尽头判定灵敏度）和 `left_scroll.lines`（翻屏量是否够）。

## 清华镜像（pypi.org 直连不通时）

```bash
mkdir -p ~/.config/uv
echo 'index-url = "https://pypi.tuna.tsinghua.edu.cn/simple"' > ~/.config/uv/uv.toml
```
