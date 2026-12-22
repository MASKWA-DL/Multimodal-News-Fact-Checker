# 运行说明

适用于**修改调整阶段**，含 `b21f46f` 之后的功能测试修复。可启动[网页工作台](#网页工作台)，也可以直接运行命令行样例。两者共用核验逻辑。

> 所有命令都必须在**本目录**（`code/`）下执行。代码使用相对路径读取提示词模板与配置文件，换目录会直接报错。

## 一、环境要求

| 项目 | 要求 |
|---|---|
| Python | 3.10.x（本机验证版本 3.10.11） |
| 操作系统 | Windows（当前环境），Linux 需另建虚拟环境 |
| GPU | 不需要，纯 CPU 即可运行 |
| 网络 | 需要能访问模型接口与搜索接口 |

本机已有虚拟环境时可直接使用 `venv\Scripts\python.exe`。Git 仓库不包含虚拟环境，首次克隆请先按第七节安装依赖。

## 二、配置密钥

在 `code/` 下创建本地配置。以下命令会保留已有文件。

```powershell
if (-not (Test-Path -LiteralPath "config/api_keys.yaml")) {
    Copy-Item -LiteralPath "config/api_keys.example.yaml" -Destination "config/api_keys.yaml"
}
```

在 `config/api_keys.yaml` 中填写实际使用的密钥。

```yaml
deepseek_api_key: '<你的 DeepSeek 开放平台密钥>'
serper_api_key: '<你的 Serper API 密钥>'
```

说明：

- 网页和命令行样例默认使用 `deepseek-flash`，通过 `https://api.deepseek.com` 接收文本和图片。接口地址不受 `OPENAI_BASE_URL` 影响。
- 直接在 Python 里调用时，用 `FactChecker(llm="deepseek")` 复用网页的模型配置。为兼容已有脚本，无参数的 `FactChecker()` 仍默认使用 `gpt_4o_mini`。
- 默认关闭深度思考以缩短多轮核验的等待时间。报告中的费用按高峰期未命中缓存的单价估算，实际费用以 DeepSeek 开放平台账单为准。
- `serper_api_key` 用于网页、图片和 Lens 反向检索。缺少该密钥时回退到 DuckDuckGo，可用动作受限，也可能遇到限流。
- 该文件已被 `.gitignore` 排除，**不要提交**。

## 三、启动命令（Windows PowerShell）

```powershell
$env:PYTHONUTF8="1"
$env:NLTK_DATA="$PWD\nltk_data"

.\venv\Scripts\python.exe -m scripts.run
```

各行作用：

| 环境变量 | 作用 | 是否必需 |
|---|---|---|
| `PYTHONUTF8` | 规避中文路径下的编码问题 | 必需 |
| `NLTK_DATA` | 语料缓存目录 | 可选，仅部分评估脚本需要 |

默认最多 5 轮。规划器按需选择工具，每轮在裁决前检查累计证据。若冲突仍未解决或缺少证据，下一轮会收到争议来源、证据缺口和补查建议。没有新动作、达到上限或得到明确结论时停止。实际调用次数和主流程耗时见当次 `stats.json`。

## 四、查看结果

运行结束后输出位于：

```
out/fact-check/<运行标识>/
├── report.md               核验报告（Markdown，含完整推理与证据链）
├── report.pdf              同一份报告的 PDF
├── result.json             结构化结果（样本标识、结论、证据列表、动作、推理、统计）
├── stats.json              本次运行的统计（耗时、调用次数、token、费用）
├── run_meta.json           本次运行的身份、状态、起止时间、错误及结果信息
├── events.jsonl            网页运行的节点事件、工具调用、来源过滤与回查记录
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

> 网页和单条样例先在 `_staging/` 生成报告，再发布到本次运行目录。发布时遇到同名文件会拒绝覆盖。失败或中断时先检查 `run_meta.json` 和 `run_record.json`，此时可能没有最终报告。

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
- 工作台不会自动把上传图片发布到公网。仓库中找不到对应图片或内容不匹配时会记录原因，跳过反查。访问或解码异常按工具故障记录。

文件名只用于查找候选地址，程序还会下载公网图片，用结构、颜色和宽高比与本地图比较；本地缓存以图片内容 SHA-256 区分。该检查为经验性一致性筛选，尚未评估真实误判率，不能代替照片来源和事件语境核查。转换格式的同图可通过，检测到不匹配时告警跳过。

## 四·补充二、来源过滤和证据质检

**检索时先排除已识别的核查内容。** 系统检查网址、跳转目标、页面元数据和部分转载标记。拦截后不会改用该结果的标题或摘要。无明确标记的转载仍可能漏过。

- 网页点开“证据检索”可看过滤原因。对应记录在 `events.jsonl` 的 `tool.filtered` 事件和 `stats.json` 的 `Tools.searcher["Filtered sources"]` 中。记录里的原始网址和拦截网址都去掉了查询参数。
- 新缓存位于 `out/temp/<引擎>_filtered_v1_cache.pckl`。旧缓存留在原处，首次重复查询可能重新消耗额度。命中新缓存后仍会筛查来源。
- 图片搜索会尝试抓取图片发布页正文。图片下载成功、接口返回 HTTP 200，都不能说明证据已被采纳。

**余下候选进入质检。** 检索时已拦截的来源不计入下表，也不计入 `dropped_sources`。

| 检查 | 由谁判断 | 处理 |
|---|---|---|
| 来源可追溯 | 程序检查 HTTP(S) 地址和有效正文，去掉媒体引用后至少 40 个字符 | 不通过则排除 |
| 事件相关性 | 模型：一次性判断一批来源是否属于同一主题 | 主题不符 → 排除；回答不可用时按"待核实"保留 |
| 来源独立性 | 程序规则：规范化空白后全文完全相同才确认重复，跨网址也适用 | 精确匹配先于相似判断；重复只留一份，文字相似度 ≥ 0.85 仅标"待核实"并保留 |
| 无证据兜底 | 正常检索后没有带摘要且含采纳来源的检索证据 | 本轮记为 NEI，有预算和新动作时补查 |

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

**待核实来源可以提供线索，单独不足以支撑确定结论。** 启用质检后，可用检索证据必须有摘要且至少有一条 `accepted` 来源。冲突检查按来源编号逐条选取已采纳的正文。同批出现待核实、重复或被排除的来源，不影响其他合格来源进入比对候选。

如果检索有失败、没有任何成功检索且没有可用证据，任务记为核验未完成，不输出事实结论。正常检索后仍缺证或冲突未解，才可能得到最终的证据不足（NEI）。

文字证据质检的历史验收范围见[第 2 阶段验收报告](../测试/第2阶段验收报告.md)。独立图片语境检查和完整证据充分性分析仍未实现。

`FactChecker(llm=..., check_evidence_quality=False)` 会同时关闭证据质检与冲突检查。远程检索的来源过滤仍然生效。

## 五、修改核验的内容

核验自己的图文时，建议直接在网页上传图片并填写完整主张。使用[命令行样例](scripts/run.py)时，以下三处控制输入和模型。

| 设置 | 用法 |
|---|---|
| 图片 | 默认读取 `in/example/sahara.webp`。在 PowerShell 中设置 `$env:FACTCHECK_SAMPLE="in/example/sahara.jpg"` 可切换图片，清除该变量后恢复默认值 |
| 主张 | 修改入口中的 `CLAIM_TEXT`。脚本依次拼接 `The image`、图片和该字段。仅改变图片路径时配文不会跟着变化 |
| 模型 | `MODEL` 使用 `config/available_models.csv` 中的别名。切换前需核对图文能力、接口实现和对应密钥 |

## 六、常见问题

| 现象 | 原因与处理 |
|---|---|
| 发布页缺少正文 | 部分站点无法抓取，检查图片发布页可访问性和质检原因。Firecrawl 不可用时会尝试直连解析。 |
| 搜索回退到 DuckDuckGo | 检查 `serper_api_key` 是否配置。回退渠道可能限流。 |
| Serper 网页或图片检索超时 | 连接超时 5 秒，读取超时 15 秒，超时最多尝试 3 次。授权与额度问题须检查账户。Lens 有独立的请求策略。 |
| 报编码错误 / 中文路径相关异常 | 确认已设置 `PYTHONUTF8=1`。 |
| 首次运行很慢 | 需要下载分词词表并建立检索缓存，之后会快一些。 |
| 反查图片（reverse_search）不可用 | 在检索详情中区分未规划、图片未匹配、接口异常。检查 Serper 密钥、托管地址与公网图片内容。 |

## 七、重建虚拟环境（仅在需要时）

```powershell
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

## 网页工作台

本机网页界面：上传图片并填写主张文本，页面实时显示核验过程，结束后可查看和下载报告。

启动（Windows PowerShell）：

```powershell
$env:PYTHONUTF8="1"
$env:NLTK_DATA="$PWD\nltk_data"
.\venv\Scripts\python.exe -m webapp.server
```

然后在浏览器打开 `http://127.0.0.1:8765`。

| 页面元素 | 说明 |
|---|---|
| 输入区 | 选择图片、填写主张，点击“开始核验” |
| 过程图 | 七个节点展示规划、检索、质检、归纳、冲突检查、事实判定和报告生成。点击节点可按轮次查看记录，回查路线跟随后端裁决事件 |
| 实时日志 | 流式显示本次运行的 `log.txt`。模型请求与回复可单独查看 `model_communication.txt` |
| 结果区 | 结论（中英文）、采纳/剔除的证据及理由、未解决的问题，以及 report.md / report.pdf / result.json / 日志的下载链接 |
| 历史记录 | 列出最近 30 次运行。有事件文件的已完成任务可以回放，回放不会再次调用模型或搜索接口 |

说明与限制：

- 同一服务实例一次只启动一条任务，忙时返回 `busy`，不自动排队。实际运行会消耗模型与检索额度。
- 反查条件见第四节。网页上传内容与内置样本字节完全相同时会恢复样本原名，便于查找已发布的图片。
- 端口可用环境变量 `FACTCHECK_WEB_PORT` 修改（默认 8765）。
- 前端只增加入口与展示，不改变核验逻辑；命令行用法继续可用。运行时的结构化事件写入该次运行的 `events.jsonl`，未设置 `FACTCHECK_EVENT_LOG` 时为空操作，不影响命令行运行与离线测试。

## 九、离线回归与注意事项

在已配置环境中运行以下命令。原 [28 项回归](../测试/API联调与图片检索复测-2026-12-19.md)基础上新增 5 项，覆盖混合批次冲突检查、中文结论一致性及 Google 地区跳转链接。离线测试不调用付费接口。

```powershell
.\venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
```

- 密钥只写在 `config/api_keys.yaml`，不要写进代码或提交到版本库。
- 修改代码后建议先跑一次 `python -c "import factcheck.fact_checker"` 确认导入无误。
- 详细流程、各轮反馈字段和故障排查见[架构与流程实现](../架构与流程实现.md)。
