# 运行说明

本文件说明如何在本机启动一次图文事实核验，以及环境、配置和常见问题的处理。

> 所有命令都必须在**本目录**（`code/`）下执行。代码使用相对路径读取提示词模板与配置文件，换目录会直接报错。

## 一、环境要求

| 项目 | 要求 |
|---|---|
| Python | 3.10.x（随项目提供的虚拟环境基于 3.10.11） |
| 操作系统 | Windows（当前环境），Linux 需另建虚拟环境 |
| GPU | 不需要，纯 CPU 即可运行 |
| 网络 | 需要能访问模型接口与搜索接口 |

项目已附带虚拟环境 `venv/`，一般无需重建，直接用 `venv\Scripts\python.exe` 启动即可。

## 二、配置密钥

密钥文件：`config/api_keys.yaml`

```yaml
openai_api_key: '<你的模型接口密钥>'     # 走 OpenAI 兼容协议
serper_api_key: '<你的 Google 搜索密钥>'
```

说明：

- `openai_api_key` 填的是**OpenAI 兼容接口**的密钥，具体指向哪个服务由环境变量 `OPENAI_BASE_URL` 决定（见下一节）。
- `serper_api_key` 用于网页与图片检索。不填会退回 DuckDuckGo，但该渠道限流严重，实际不可用。
- 该文件已被 `.gitignore` 排除，**不要提交**。

## 三、启动命令（Windows PowerShell）

```powershell
cd "E:\云大资料\大三课程材料\网安中训\工程\code"

$env:PYTHONUTF8="1"
$env:OPENAI_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
$env:HF_ENDPOINT="https://hf-mirror.com"
$env:NLTK_DATA="$PWD\nltk_data"

.\venv\Scripts\python.exe -m scripts.run
```

各行作用：

| 环境变量 | 作用 | 是否必需 |
|---|---|---|
| `PYTHONUTF8` | 规避中文路径下的编码问题 | 必需 |
| `OPENAI_BASE_URL` | 指定模型接口地址（OpenAI 兼容） | 必需 |
| `HF_ENDPOINT` | 模型下载镜像 | 可选，仅地理定位组件需要 |
| `NLTK_DATA` | 语料缓存目录 | 可选，仅部分评估脚本需要 |

跑一次约 5 轮迭代、38 次模型调用、10 次检索，耗时 7～8 分钟。

## 四、查看结果

运行结束后输出位于：

```
out/fact-check/<运行标识>/
├── report.md        核验报告（Markdown，含完整推理与证据链）
├── report.pdf       同一份报告的 PDF
├── stats.json       本次运行的统计（耗时、调用次数、token、费用）
└── media/           报告中引用的图片
```

`<运行标识>` 由**启动时**的秒级时间戳生成，形如 `2026-12-09_09-30-15`；若同一秒内已存在同名目录，会自动追加序号（`…_2`、`…_3`）。程序结束时会打印实际路径。

报告结构：主张 → 动作记录 → 证据 → 推理 → 结论 → 核验理由。

> 说明：每次运行写入独立目录，不会覆盖之前的报告；同一目录重复保存仍会覆盖，需要保留时请换目录。历史结果可直接对比，清理时手动删除对应目录即可。

## 五、修改核验的内容

入口脚本 `scripts/run.py`：

```python
output_dir = make_run_dir()          # 每次运行一个独立目录

fact_checker = FactChecker(llm="qwen3_vl_plus")
claim = ["The image",
         Image("in/example/sahara.webp"),
         "shows the Sahara in 2023 covered with snow!"]
report, meta = fact_checker.verify_claim(claim)

report.save_to(output_dir)
```

- 换图片：把文件放进 `in/example/`，改 `Image("...")` 的路径。
- 换主张：改 `claim` 列表里的文字（列表按顺序拼接成完整主张）。
- 换模型：`llm="..."` 填 `config/available_models.csv` 里登记的简写；新增模型在该表加一行即可。

## 六、常见问题

| 现象 | 原因与处理 |
|---|---|
| `Firecrawl is not running! Falling back to Beautiful Soup` | 网页抓取服务未启动，自动降级为直连解析。**属正常降级**，不影响运行，部分站点可能抓不到正文。 |
| `Geolocator could not be loaded and will be skipped` | 地理定位组件需要下载模型权重，当前网络拿不到，已自动跳过。不影响其余流程。 |
| `No Serper API key provided. Falling back to DuckDuckGo` | 未配置搜索密钥。DuckDuckGo 会返回 202 限流，实际检索不到结果。 |
| `Unable to reach Serper API: Connection timed out` | 搜索接口网络抖动，程序会自动重试。 |
| 报编码错误 / 中文路径相关异常 | 确认已设置 `PYTHONUTF8=1`。 |
| 首次运行很慢 | 需要下载分词词表并建立检索缓存，之后会快一些。 |
| 反查图片（reverse_search）不可用 | 该动作需要付费的图像识别服务，当前未接入。 |

## 七、重建虚拟环境（仅在需要时）

```powershell
cd "E:\云大资料\大三课程材料\网安中训\工程\code"
$env:PYTHONUTF8="1"
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt --index-url https://pypi.tuna.tsinghua.edu.cn/simple --only-binary pyreqwest-impersonate
```

已知需要额外处理的两处依赖问题（当前环境的做法，供重建时参考）：

1. **`pyarrow` 需降到 11.0.0**：`datasets==1.17.0` 使用了新版 pyarrow 已移除的接口，直接装最新版会在 `import datasets` 时报错。
2. **`pyreqwest-impersonate` 需用 0.5.0 的预编译包**：最新版只有源码包，需要 Rust 工具链；上面的 `--only-binary` 参数即为此设置。

## 八、其他入口（当前未配置数据，暂不可用）

| 脚本 | 用途 | 前置条件 |
|---|---|---|
| `scripts/run_config.py` | 按 YAML 配置批量实验 | 需先准备对应数据集的本地数据 |
| `scripts/run_batch.py` | 依次执行多个配置 | 同上 |

数据准备与评测不在本说明范围内。

## 九、注意事项

- 密钥只写在 `config/api_keys.yaml`，不要写进代码或提交到版本库。
- 修改代码后建议先跑一次 `python -c "import factcheck.fact_checker"` 确认导入无误。
- 详细架构与改造指引见项目根目录的 `架构与流程实现.md`。
