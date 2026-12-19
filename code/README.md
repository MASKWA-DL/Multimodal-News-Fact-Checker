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
deepseek_api_key: '<你的 DeepSeek 开放平台密钥>'
serper_api_key: '<你的 Google 搜索密钥>'
```

说明：

- 网页和命令行样例默认使用 `deepseek-flash`，通过 `https://api.deepseek.com` 接收文本和图片。接口地址不受 `OPENAI_BASE_URL` 影响。
- 默认关闭深度思考以缩短多轮核验的等待时间。报告中的费用按高峰期未命中缓存的单价估算，实际费用以 DeepSeek 开放平台账单为准。
- `serper_api_key` 用于网页与图片检索。不填会退回 DuckDuckGo，但该渠道限流严重，实际不可用。
- 该文件已被 `.gitignore` 排除，**不要提交**。

## 三、启动命令（Windows PowerShell）

```powershell
cd "E:\云大资料\大三课程材料\网安中训\工程\code"

$env:PYTHONUTF8="1"
$env:HF_ENDPOINT="https://hf-mirror.com"
$env:NLTK_DATA="$PWD\nltk_data"

.\venv\Scripts\python.exe -m scripts.run
```

各行作用：

| 环境变量 | 作用 | 是否必需 |
|---|---|---|
| `PYTHONUTF8` | 规避中文路径下的编码问题 | 必需 |
| `HF_ENDPOINT` | 模型下载镜像 | 可选，仅地理定位组件需要 |
| `NLTK_DATA` | 语料缓存目录 | 可选，仅部分评估脚本需要 |

跑一次约 5 轮迭代、38 次模型调用、10 次检索，耗时 7～8 分钟。

## 四、查看结果

运行结束后输出位于：

```
out/fact-check/<运行标识>/
├── report.md               核验报告（Markdown，含完整推理与证据链）
├── report.pdf              同一份报告的 PDF
├── result.json             结构化结果（样本标识、结论、证据列表、动作、推理、统计）
├── stats.json              本次运行的统计（耗时、调用次数、token、费用）
├── run_meta.json           本次运行的身份、状态、起止时间、错误及结果信息
├── log.txt                 完整过程日志（检索、抓取、判定）
├── model_communication.txt 每次模型问答的完整提示与回复
└── media/                  报告中引用的图片
```

`<运行标识>` 由**启动时**的秒级时间戳生成，形如 `2026-12-09_09-30-15`；若同一秒内已存在同名目录，会自动追加序号（`…_2`、`…_3`）。程序结束时会打印实际路径。

两个标识要区分开：

| 标识 | 来源 | 变化规律 |
|---|---|---|
| **运行标识 run_id** | 启动时间戳 | 每次运行都不同 |
| **样本标识 sample_id** | 主张文本＋图片字节的哈希 | 同一份输入永远相同，跨机器跨目录一致 |

报告首行、`run_meta.json`、`result.json` 中都能找到 `sample_id`，可用它把同一份输入的多次运行关联起来比较。

`run_meta.json` 启动时登记 `running`，结束时记录 `completed`、`invalid_input`、`failed`、`interrupted` 或 `exited`。多主张入口在 `claim_NN/` 分别保存报告和 JSON，根目录记录已完成数量及失败位置。异常运行不能作为整次核验完成；已完成的单条结果可保留。

报告结构：主张 → 动作记录 → 证据 → 推理 → 结论 → 核验理由。

> 说明：每次运行写入独立目录，不会覆盖之前的报告；同一目录重复保存仍会覆盖，需要保留时请换目录。历史结果可直接对比，清理时手动删除对应目录即可。

## 四·补充、反向图片搜索

`reverse_search` 动作通过 **Serper 的 Google Lens 接口**实现，不需要 Google Cloud Vision。

| 项目 | 说明 |
|---|---|
| 计费 | 调用量需考虑重试，额度及金额以 Serper 账户为准；`stats.json` 的模型成本估算不包含搜索费用 |
| 前提 | **Serper 只能读取公网图片地址**，本地文件不能直接反查 |
| 做法 | 把待核验图片发布到图片仓库，程序按文件名拼出 raw 链接后反查 |

图片仓库地址写在 `config/image_host.yaml`：

```yaml
base_url: "https://raw.githubusercontent.com/<用户名>/<仓库>/main/images/"
```

- 仓库必须 **public**，分支与默认分支一致
- 仓库里的文件名与本地一致；若本地是 `.webp`、仓库是 `.jpg`，程序会自动尝试 `.jpg/.jpeg/.png`
- 图片**没发布**时不会报错：记录一条警告，本次跳过反查，其余流程照常

文件名只用于查找候选地址，程序还会下载公网图片，用结构、颜色和宽高比与本地图比较；本地缓存以图片内容 SHA-256 区分。该检查为经验性一致性筛选，尚未评估真实误判率，不能代替照片来源和事件语境核查。转换格式的同图可通过，检测到不匹配时告警跳过。

## 四·补充二、证据质量检查

检索回来的每条来源都要先过一道质量关口，**不合格的来源不会进入摘要、报告和判断**。

| 检查 | 由谁判断 | 处理 |
|---|---|---|
| 来源可追溯 | 程序规则：地址是否为 http(s)、正文是否过短 | 不通过 → 排除 |
| 事件相关性 | 模型：一次性判断一批来源是否属于同一主题 | 主题不符 → 排除；回答不可用时按"待核实"保留 |
| 来源独立性 | 程序规则：规范化空白后全文完全相同才确认重复，跨网址也适用 | 精确匹配先于相似判断；重复只留一份，文字相似度 ≥ 0.85 仅标"待核实"并保留 |
| 无证据兜底 | 程序规则：全程没有任何可用来源 | 结论强制为 NEI，并改写最终判断 |

判定结果会写进报告，**按来源计数**：

```
> 证据质量检查：共 7 条来源（采纳 7），检索批次 2 次。
> - 与主张所述主题不同：https://...
```

`result.json` 中：

- `evidence[]` 只放保留的来源，每条自带 `quality`（状态、各项检查、理由）
- `dropped_sources[]` 放被剔除的来源，同样带地址与理由，便于追溯
- `evidence_quality` 汇总，**批次数与来源数分开统计**
- 每个候选用 `entry_id`（批次编号＋序号）关联自己的质量记录，同网址的不同正文也分别留档

```json
"evidence_quality": {
  "counts": {"accepted": 7, "pending": 0, "downgraded": 0, "excluded": 0},
  "sources_total": 7,
  "batches": 2,
  "batches_without_usable_source": 0,
  "reasons": ["..."]
}
```

状态含义：

| 状态 | 含义 |
|---|---|
| `accepted` | 通过全部检查 |
| `pending` | 保留但有一项检查未能完成（模型回答不可用、疑似转载等），报告中会写明原因 |
| `downgraded` | 判定为重复转载，未采用 |
| `excluded` | 不可核实或主题不符，未采用 |

**注意**：事件相关性只排除"主题不同"的来源（例如用体育新闻佐证天气），**同一主题但年份或地点不同**的来源仍保留——它们往往正是反驳主张的关键证据。

当前文字证据质量关口已通过独立技术复验，详情见[第 2 阶段验收报告](../测试/第2阶段验收报告.md)。待核实来源仍计入可用来源；独立图片语境检查和完整证据充分性分析尚未实现，不能由本节功能推断全部事实判断准确。

关闭方式：`FactChecker(llm=..., check_evidence_quality=False)`。
## 五、修改核验的内容

入口脚本 `scripts/run.py`：

```python
output_dir = make_run_dir()          # 每次运行一个独立目录

fact_checker = FactChecker(llm="deepseek")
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
| 反查图片（reverse_search）不可用 | 检查 Serper 密钥、图片托管配置及公网图片是否对应本地输入；未发布、不匹配或接口失败时会告警并跳过。 |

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

## 八·补充、前端界面（阶段 4，第一版）

本机网页界面：上传图片并填写主张文本，页面实时显示核验过程，结束后可查看和下载报告。

启动（Windows PowerShell）：

```powershell
cd "E:\云大资料\大三课程材料\网安中训\工程\code"
$env:PYTHONUTF8="1"
$env:NLTK_DATA="$PWD\nltk_data"
.\venv\Scripts\python.exe -m webapp.server
```

然后在浏览器打开 `http://127.0.0.1:8765`。

| 页面元素 | 说明 |
|---|---|
| 输入区 | 选择图片、填写主张，点击“开始核验” |
| 过程图 | Planner → Actor → 质量关口 → Judge → DocSummarizer，当前活跃的节点发光；下方工具条显示网页搜索 / 图片搜索 / 反向图片检索 / 地理定位 / 证据冲突检查 |
| 实时日志 | 流式显示本次运行的 `log.txt` |
| 结果区 | 结论（中英文）、采纳/剔除的证据及理由、未解决的问题，以及 report.md / report.pdf / result.json / 日志的下载链接 |
| 历史记录 | 列出 `out/fact-check/` 下的历史运行，可点开回看 |

说明与限制：

- 同一时间只跑一条核验任务（并发会互相影响缓存）；每次约 1—4 分钟，有模型与搜索费用。
- 上传的图片若要使用反向图片检索，必须已在 `config/image_host.yaml` 指向的图片仓库中有同名文件；否则按原有逻辑跳过并在事件与日志中说明原因。
- 端口可用环境变量 `FACTCHECK_WEB_PORT` 修改（默认 8765）。
- 前端只增加入口与展示，不改变核验逻辑；命令行用法继续可用。运行时的结构化事件写入该次运行的 `events.jsonl`，未设置 `FACTCHECK_EVENT_LOG` 时为空操作，不影响命令行运行与离线测试。

## 九、注意事项

- 密钥只写在 `config/api_keys.yaml`，不要写进代码或提交到版本库。
- 修改代码后建议先跑一次 `python -c "import factcheck.fact_checker"` 确认导入无误。
- 详细架构与改造指引见项目根目录的 `架构与流程实现.md`。
