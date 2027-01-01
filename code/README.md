# 运行说明

[网页工作台](#十一网页工作台)和命令行样例共用核验逻辑。当前版本可按[新闻要素、来源分组和检索工具](#四查看结果)追查引用，也可配置[备用检索密钥](#二配置密钥)。[第 6 阶段实验记录](../测试/第6阶段-效果验证/效果验证报告.md)中的开发集 100 条、测试集 200 条均使用调整前的程序，测试集判对 123/200（61.5%）。当前版本未重测该成绩。

> 下文命令均在 `code/` 目录执行。核验程序用相对路径读取提示词和配置。

**只复核历史成绩**时，运行以下命令。它读取原有样本表和评分记录，使用 Python 标准库，无需启动工作台、配置密钥或下载原图。

```powershell
python -X utf8 ../测试/第6阶段-效果验证/离线复核评分.py
```

**同时核对程序版本**时，在[历史版本 `ce9cf97`](https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker/tree/ce9cf972c22904f33c391a9385ae476676c2f556)的独立副本中进入 `code/`，给上面的命令加上 `--check-code`。这个副本同时包含复核脚本和与实测清单一致的 156 个程序文件。在当前版本使用该参数会提示“文件已变化”。

线上核验会使用模型和检索额度。批量运行还需要完整的本机图像和实验清单。仓库只提供[文字记录和图像摘要](../验证样本/README.md)，本机开发集浏览页沿用原始运行路径 `out/train-100/report.html`，测试集浏览页为 `out/test-200/report.html`。

## 一、环境要求

| 项目 | 要求 |
|---|---|
| Python | 3.10.x（本机验证版本 3.10.11） |
| 操作系统 | Windows（当前环境），Linux 需另建虚拟环境 |
| GPU | 不需要，纯 CPU 即可运行 |
| 网络 | 需要能访问模型接口与搜索接口 |

本机已有虚拟环境时可直接使用 `venv\Scripts\python.exe`。Git 仓库不包含虚拟环境，首次克隆请先按第九节安装依赖。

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
serper_api_key_backup: ''  # 可选，留空不切换
```

- 网页和命令行样例默认使用 `deepseek-flash`，通过 `https://api.deepseek.com` 接收文本和图片。接口地址不受 `OPENAI_BASE_URL` 影响。
- 直接在 Python 里调用时，用 `FactChecker(llm="deepseek")` 复用网页的模型配置。为兼容已有脚本，无参数的 `FactChecker()` 仍默认使用 `gpt_4o_mini`。
- 默认关闭深度思考以缩短多轮核验的等待时间。报告中的费用按高峰期未命中缓存的单价估算，实际费用以 DeepSeek 开放平台账单为准。
- `serper_api_key` 用于网页、图片和 Lens 反向检索。缺少该密钥时回退到 DuckDuckGo，可用动作受限，也可能遇到限流。
- 只有需要[临时公开本地图片供 Lens 反搜](#临时反搜)时，才需要自己的公开图片仓库和 GitHub 令牌。克隆本项目不会获得原图片仓库的写入权限。
- 该文件已被 `.gitignore` 排除，**不要提交**。

**备用 Serper 额度。** 有第二枚获准使用的密钥时，填入 `serper_api_key_backup`，主密钥仍填在 `serper_api_key`。两者相同、缺少主密钥或调用方另行指定其他密钥时，不会动用备用额度。

| 触发条件 | 处理 |
|---|---|
| 批量运行检查到主账户余额不大于零 | 检查备用账户。两个账户都没有额度时停止批量运行 |
| 检索返回 HTTP 400 或 402，且消息明确为 `Not enough credits`、`Insufficient credits` 或 `No credits left` | 当前进程改用备用密钥，把被拒的请求重发一次。Lens 复用原图片网址。后续网页、图片和反搜共用这次切换，原配置文件不变 |
| 只有超时、401/403、429、5xx、其他参数错误或空结果 | 不切换。按原检索工具的规则重试或记录异常 |

新进程会重新读取配置并从主密钥开始。批量脚本的 `start-*.json` 和 `balance-*.json` 用 `serper_source` 标明查余额时使用的账户（`primary` 或 `backup`）。每次搜索的实际扣费以账户账单为准。模拟场景见[切换复测](../测试/补充复测/04-检索额度与备用密钥切换复测.md)。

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

默认最多 5 轮。规划器选择工具，每次检索后立即质检，本轮检索完成后再归纳和判定。未解冲突、缺少证据或支持性引用不足时，下一轮会收到相应缺口和补查建议。没有新动作、达到上限或得到明确结论时停止。实际调用次数和主流程耗时见当次 `stats.json`。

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

**怎样从新闻要素查回出处**

1. 在 `report.md` 的“新闻要素与证据索引”中找到要素，例如 `F1 · 地点`。查看对应的支持、反对或背景来源编号，再到“来源清单”按编号找网址。
2. 在 `result.json` 中查看 `fact_index`。每个要素的 `links` 保存来源编号 `source`、关系 `stance`、质检等级 `quality` 和原文片段 `quote`。用 `source` 匹配 `evidence[].quality.entry_id` 即可找到来源详情。
3. 比较各轮 `rounds[].fact_index`，可以看到哪一轮补上了证据。若 `index_note` 有提示，请结合逐条来源复核。旧记录可能没有这些字段。

“有直接证据”也可能指原文直接反对该要素。请查看引文方向，整条主张的结论以 `verdict` 为准。

**怎样核对来源和裁决**

在 `report.md` 或 PDF 的“来源与证明范围”查看同组原因与原文。要追查某次判断为何改变，可按下表读取 `result.json`。旧报告可能缺少这些字段。

| 想知道什么 | 要查的字段 |
|---|---|
| 网页是谁发布、引用了谁 | `evidence[].provenance` 中的 `publisher`、`attribution`、`origin_url`、`quote` 和 `participation` |
| 多个页面是否来自同一消息 | `source_groups` 给出组内编号。`source_assessments` 按编号记录 `relation`、`links`、`grade` 和 `shows`，也可直接查看 `evidence[].assessment`。不同组仍可能共享上游 |
| 主张要求证明什么 | `claim_scope.predicate` 是待核对的原话，`level` 区分声明公告、实际发生或完成、一般事实。上述范围、分组和评估可在 `rounds[]` 中逐轮查看 |
| 初判支持为何变成证据不足 | 比较 `rounds[].initial_verdict` 和 `verdict`，按 `grounding.sources` 查引用。若 `feedback.reason` 为 `scope`，查看 `gap` 和 `next_search`。例如，原文只记录宣布融资，仍需查证是否已完成 |

**怎样判断检索工具是否起作用**

报告中的“检索工具与证据贡献”对应 `tool_status`。按 `web_search`、`image_search` 或 `reverse_search` 查看 `enabled`、`status`、`reason`、`attempts`、`cited` 和 `impact`。`cited` 是末轮裁决实际引用的来源编号。工具返回过材料但没有被直接引用时，这个列表可以为空。

| 状态 | 含义 |
|---|---|
| `not_applicable`、`disabled`、`unused` | 不适用、未启用、已启用但本次没有调用 |
| `skipped`、`failed` | 不满足使用条件而跳过、实际执行失败。具体原因见 `reason` |
| `empty`、`filtered` | 成功但没有新来源、返回过候选但没有可用摘要 |
| `success`、`mixed` | 取得可用来源、多次执行结果不一致。逐次结果见 `attempts` |

> 网页和单条样例先在 `_staging/` 生成报告，再发布到本次运行目录。发布时遇到同名文件会拒绝覆盖。失败或中断时先检查 `run_meta.json` 和 `run_record.json`，此时可能没有最终报告。

## 五、反向图片搜索

`reverse_search` 动作通过 **Serper 的 Google Lens 接口**实现，不需要 Google Cloud Vision。

网页检索用文本找文章，也能下载文内插图比对。普通图搜用关键词找候选图片。反搜用输入图的公开网址寻找历史出处。三类动作分开记录。[雪景案例](../测试/补充复测/03-同源转载与裁决充分性.md)中反搜下载失败，但网页插图与输入局部对齐，末轮引用的 `2:1` 归在 `web_search`。

| 项目 | 说明 |
|---|---|
| 计费 | 调用量需考虑重试，额度及金额以 Serper 账户为准；`stats.json` 的模型成本估算不包含搜索费用 |
| 前提 | **Serper 只能读取公网图片地址**，本地文件不能直接反查 |
| 已有公开副本 | 默认按 [`config/image_host.yaml`](config/image_host.yaml) 查找并核对已发布的同一张图，无需 GitHub 令牌 |
| 只有本地图片 | 要通过 GitHub 临时托管这张图，请先配置自己的公开仓库，再单次授权上传。程序不会向项目作者的仓库自动上传 |

### 如何判断是否同图

默认单图流程启用反搜时，首轮先用输入图查询一次 Lens，最多取 10 条候选。网页和普通图片搜索每次仍至多取 5 条。程序会移除网页或模型写出的图片编号。Lens 优先比较返回的候选图，没有直链时可尝试同域插图。候选下载失败或无法解码时可尝试缩略图。被过滤的来源不走该回退路径。

系统也会比对普通图搜预览图，以及每条主张最多 6 个网页、每页最多两幅候选插图。只有实际匹配的插图才能带上它自己的图注。先核对像素，再用 OpenCV 的 SIFT 特征点和 RANSAC 检查裁剪、缩放、压缩后的局部对齐。少量强几何对应但原始亮度误差偏大的候选，会再比平滑后的结构及细节纹理。报告区分像素一致、局部对齐、相似、未找到可靠对应、未能比对。测量值保存在 `result.json` 的 `evidence[].image_comparison` 中。

局部对齐能支持两张图来自同一照片，不能证明配文、地点或时间属实。低权重帖子的标题仍需独立佐证。未找到对应也不能排除其他版本。临时托管副本仍沿用原来的整图校验。

有保留材料时，默认单图四分类的[裁决提示](factcheck/prompts/photo_judge.md)使用输入图、主张、来源编号及当前争议。确定结论须引用已采纳文字，声称图片匹配须引用对应的实测编号。可查看 `rounds[].grounding` 的证据关联、来源编号和关键事实，以及 `review` 和 `feedback` 里的复核与补查记录。缺乏实测匹配的间接归属或无依据的同图说法会触发一次复核。仍依赖无依据的同图说法时，本轮返回「证据不足」，按现有规则决定是否继续检索。

### 临时反搜

**仓库只需创建一次，每次临时公开的是图片附件。** 只上传有权公开的图片。任何人都可能下载公开附件，GitHub 不保证自动过期，程序删除后第三方也可能保留副本。

1. [新建 GitHub 仓库](https://github.com/new)，例如 `factcheck-images`。选择 **Public**，勾选 **Add a README file** 建立默认分支。请使用专用仓库，避免给图片托管程序授予项目源码的写入权限。
2. [创建细粒度令牌](https://github.com/settings/personal-access-tokens/new)。选择该仓库的所有者，在 **Only select repositories** 中只选刚建的图片仓库，将 **Contents** 设为 **Read and write**，用于创建 Release、上传及删除附件。
3. 在本机 `code/config/api_keys.yaml` 中填写下面两项，保留已有的模型与 Serper 配置。将示例中的 `your-name` 换成实际用户名或组织名。仓库名不含网址、分支或 `.git` 后缀。

```yaml
github_image_repo: 'your-name/factcheck-images'
github_image_token: '替换为该仓库的细粒度令牌'
```

也可使用环境变量 `FACTCHECK_GITHUB_IMAGE_REPO` 和 `FACTCHECK_GITHUB_IMAGE_TOKEN`，分别优先于文件中的同名设置。修改环境变量后重启工作台。不要把令牌写进 `image_host.yaml`、聊天、报告或 Git。

在 `code/` 目录执行本地检查，确认打印的仓库名正确。此命令不会联网或上传图片，也无法验证令牌权限。

```powershell
.\venv\Scripts\python.exe -m factcheck.temporary_host --check-config
```

在工作台选图后勾选“允许本次反搜临时公开配图”。换图或提交成功后勾选自动取消。只有实际反搜且缓存未命中时才上传。首次使用时程序会核对仓库是否公开，按需创建 `lens-temporary` 预发布和标签。请在“证据检索”中查看上传、核对与清理状态。

| 需要检查什么 | 在 `code/` 目录执行 | 影响 |
|---|---|---|
| 验证真实上传和删除权限（可选） | `.\venv\Scripts\python.exe -m factcheck.temporary_host --self-test` | **会公开上传**一张生成的色块图，再匿名下载核对并尝试删除。不会调用模型或 Lens |
| 补删待清理附件 | `.\venv\Scripts\python.exe -m factcheck.temporary_host` | 只处理本机登记且属于当前仓库的附件，保留预发布及标签 |

**换仓库前请先清理旧附件。** 若删除失败，图片可能仍然公开。保留 `out/temp/github-images/` 中的记录，恢复对应仓库和令牌配置后执行补删命令，并到该仓库的 Releases 页面核对。旧版没有记录仓库名的空标记只对应历史仓库 `MASKWA-DL/factcheck-images`。配置或权限问题可先核对仓库名、可见性、令牌有效期和授权范围。

命令行核验可将 `FACTCHECK_TEMP_IMAGE_PATH` 设为本次输入图片的完整路径。程序库调用时也可给 `serper_lens` 配置传入 `temporary_image`，逐条指定。网页只接受本次提交的 `temporary_host: true`，不会继承命令行的授权。

### 默认反搜

已有公开图片的地址前缀写在 `config/image_host.yaml`。这个设置只供默认反搜读取，不控制临时附件的上传目标。使用临时托管时无需事先把照片提交到 Git。

```yaml
base_url: "https://raw.githubusercontent.com/<用户名>/<仓库>/main/images/"
```

- 仓库必须 **public**，分支与默认分支一致
- 仓库里的文件名与本地一致；若本地是 `.webp`、仓库是 `.jpg`，程序会自动尝试 `.jpg/.jpeg/.png`
- 未勾选临时公开时，找不到对应图片或内容不匹配会记录原因并跳过。访问或解码异常按工具故障记录。

文件名只用于查找候选地址，程序还会下载公网图片，用结构、颜色和宽高比与本地图比较；本地缓存以图片内容 SHA-256 区分。该检查为经验性一致性筛选，尚未评估真实误判率，不能代替照片来源和事件语境核查。转换格式的同图可通过，检测到不匹配时告警跳过。

## 六、来源过滤和证据质检

**检索时先排除已识别的核查内容。** 系统检查网址、跳转目标、页面元数据和部分转载标记。拦截后不会改用该结果的标题或摘要。无明确标记的转载仍可能漏过。

- 网页点开“证据检索”可看过滤原因。对应记录在 `events.jsonl` 的 `tool.filtered` 事件和 `stats.json` 的 `Tools.searcher["Filtered sources"]` 中。记录里的原始网址和拦截网址都去掉了查询参数。
- 新缓存位于 `out/temp/<引擎>_filtered_v1_cache.pckl`。旧缓存留在原处，首次重复查询可能重新消耗额度。命中新缓存后仍会筛查来源。
- 图片搜索会尝试抓取图片发布页正文。图片下载成功、接口返回 HTTP 200，都不能说明证据已被采纳。

**余下候选进入质检。** 检索时已拦截的来源不计入下表，也不计入 `dropped_sources`。

| 检查 | 由谁判断 | 处理 |
|---|---|---|
| 来源可追溯 | 程序检查 HTTP(S) 地址和有效正文，去掉媒体引用后至少 40 个字符 | 不通过则排除 |
| 正文重复 | 程序去掉媒体引用、合并空白，计算所提取正文的 SHA-256 指纹 | 跨网址、跨批次重复只留首条，记录首条编号。指纹不同的材料不因文字相近而降权 |
| 仅有标题或链接卡片 | 程序检查通过最低长度要求的内容是否仍缺少文章正文 | 标为低权重参考 |
| 无证据兜底 | 正常检索后没有带摘要且含采纳来源的检索证据 | 本轮记为 NEI，有预算和新动作时补查 |

判定结果会写进报告，**按来源计数**：

```
> 证据质量检查：共 7 条来源（采纳 7），检索批次 2 次。
```

`result.json` 中：

- `evidence[]` 只放保留的来源，每条自带 `quality`（状态、各项检查、理由）
- `dropped_sources[]` 放被剔除的来源，同样带地址与理由，便于追溯
- `evidence_quality` 汇总，**批次数与来源数分开统计**
- 每个候选用 `entry_id`（批次编号＋序号）关联自己的质量记录，同网址的不同正文也分别留档

```json
{
  "evidence_quality": {
    "counts": {"accepted": 7, "low_weight": 0, "downgraded": 0, "excluded": 0},
    "sources_total": 7,
    "batches": 2,
    "batches_without_usable_source": 0,
    "reasons": []
  }
}
```

状态含义：

| 状态 | 含义 |
|---|---|
| `accepted` | 通过初筛，可供分析。还要核对出处、独立性及证明范围 |
| `low_weight` | 仅有标题或链接卡片，保留背景信息并注明原因 |
| `downgraded` | 与已保留的正文重复，未进入摘要 |
| `excluded` | 地址不可用或有效文本不足，未采用 |

**质检与单条摘要都不读取新闻主张。** 系统按来源分别提取事实，保留各自的网址与上下文。后续归纳和裁决才比较主张与证据。反搜返回相似图片时，仍须核实它与待查照片的关系。不同地点可以提供回查线索，单靠地点差异无法证明图文错配。

**页面等级与初筛分开看。** [离线来源名录](resources/authority/README.md)按主机名识别发布机构。结合报道领域和文章类型，页面分为相关机构 A、相关媒体 B、一般资料 C、仅供参考 D 和未收录 U。已采纳的列表页也可能标为 D。U 级仍可提供一手材料。程序还核对上游链接、公告引文和署名，不按网站数量或等级决定真假。

**低权重参考只补充背景，不单独触发核实任务，也不计作独立佐证。** 同一批先展示采纳来源的摘要，再列低权重参考。旧记录中的 `pending` 在前端按低权重参考显示。启用质检后，至少一条 `accepted` 来源本身须有可用摘要。冲突检查按来源编号逐条选取这些来源的正文。

如果检索有失败、没有任何成功检索且没有可用证据，任务记为核验未完成，不输出事实结论。正常检索后仍缺证或冲突未解，才可能得到最终的证据不足（NEI）。

文字证据质检的历史验收范围见[第 2 阶段验收报告](../测试/第2阶段-证据质量检查/07-阶段验收报告.md)。图片语境由比图结果、来源文字和裁决共同判断。系统可以检查来源编号和比图状态，仍不能保证某篇报道中的每句话都在描述输入照片。

`FactChecker(llm=..., check_evidence_quality=False)` 会同时关闭证据质检与冲突检查。远程检索的来源过滤仍然生效。

## 七、修改核验的内容

核验自己的图文时，建议直接在网页上传图片并填写完整主张。使用[命令行样例](scripts/run.py)时，以下三处控制输入和模型。

| 设置 | 用法 |
|---|---|
| 图片 | 默认读取 `in/example/sahara.webp`。在 PowerShell 中设置 `$env:FACTCHECK_SAMPLE="in/example/sahara.jpg"` 可切换图片，清除该变量后恢复默认值 |
| 主张 | 修改入口中的 `CLAIM_TEXT`。脚本依次拼接 `The image`、图片和该字段。仅改变图片路径时配文不会跟着变化 |
| 模型 | `MODEL` 使用 `config/available_models.csv` 中的别名。切换前需核对图文能力、接口实现和对应密钥 |

## 八、常见问题

| 现象 | 原因与处理 |
|---|---|
| 发布页缺少正文 | 部分站点无法抓取，检查图片发布页可访问性和质检原因。Firecrawl 不可用时会尝试直连解析。 |
| 搜索回退到 DuckDuckGo | 检查 `serper_api_key` 是否配置。回退渠道可能限流。 |
| Serper 网页或图片检索超时 | 连接超时 5 秒，读取超时 15 秒，超时最多尝试 3 次。授权与额度问题须检查账户。Lens 有独立的请求策略。 |
| Serper 提示额度不足 | 检查[主备设置](#二配置密钥)和账户余额。只有明确耗尽时才切换。因 429 限流或超时而失败时，请查服务状态与网络 |
| 工具执行失败，无法打开报告 | 先看 `run_meta.json` 的 `error`、`tool_status`，再查 `run_record.json`。检索全部故障且没有可用证据时没有事实标签 |
| 报编码错误 / 中文路径相关异常 | 确认已设置 `PYTHONUTF8=1`。 |
| 首次运行很慢 | 需要下载分词词表并建立检索缓存，之后会快一些。 |
| 反查图片（reverse_search）不可用 | 在检索详情中区分未规划、图片未匹配、接口异常。检查 Serper 密钥、托管地址与公网图片内容。 |

## 九、重建虚拟环境（仅在需要时）

```powershell
$env:PYTHONUTF8="1"
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt --index-url https://pypi.tuna.tsinghua.edu.cn/simple --only-binary pyreqwest-impersonate
```

已知需要额外处理的两处依赖问题（当前环境的做法，供重建时参考）：

1. **`pyarrow` 需降到 11.0.0**：`datasets==1.17.0` 使用了新版 pyarrow 已移除的接口，直接装最新版会在 `import datasets` 时报错。
2. **`pyreqwest-impersonate` 需用 0.5.0 的预编译包**：最新版只有源码包，需要 Rust 工具链；上面的 `--only-binary` 参数即为此设置。

## 十、其他入口（当前未配置数据，暂不可用）

| 脚本 | 用途 | 前置条件 |
|---|---|---|
| `scripts/run_config.py` | 按 YAML 配置批量实验 | 需先准备对应数据集的本地数据 |
| `scripts/run_batch.py` | 依次执行多个配置 | 同上 |

数据准备与评测不在本说明范围内。

## 十一、网页工作台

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
| 协作流程 | 绿色“继续检索”表示质检后继续执行本轮计划，状态栏显示本轮检索进度。蓝色“裁决回查”表示返回任务规划器，开始新一轮 |
| 智能体详情 | 点击服务器查看职责和记录，可拖动旋转模型。在“证据检索”看工具结果，在“证据归纳”按轮次看要素、原文、核对范围和同源分组。按 Esc 返回。历史回放只显示当时保存的材料 |
| 实时日志 | 流式显示本次运行的 `log.txt`。模型请求与回复可单独查看 `model_communication.txt` |
| 核验结果 | 查看结论、缺口、检索工具与引用，打开报告和日志。点击“查看证据”可按质量筛选，并查看页面等级、分组依据、出处和引文 |
| 核验记录 | 按新闻文本、时间、运行状态或结论查找本机最近 30 次运行。有事件文件的已完成记录可以暂停、继续或加速回放，不会再次调用模型或搜索接口 |
| 统计分析 | 在同一批运行记录内统计状态、已完成核验的结论分布及平均耗时。点击分类可查看对应记录。此处没有标准答案，不能据此计算实验准确率 |

说明与限制：

- 同一服务实例一次只启动一条任务，忙时返回 `busy`，不自动排队。实际运行会消耗模型与检索额度。
- 反查条件见第五节。网页上传内容与内置样本字节完全相同时会恢复样本原名，便于查找已发布的图片。
- 端口可用环境变量 `FACTCHECK_WEB_PORT` 修改（默认 8765）。
- 前端只增加入口与展示，不改变核验逻辑；命令行用法继续可用。运行时的结构化事件写入该次运行的 `events.jsonl`，未设置 `FACTCHECK_EVENT_LOG` 时为空操作，不影响命令行运行与离线测试。

## 十二、离线回归与注意事项

2027-01-01 [对抗复测](../测试/补充复测/03-同源转载与裁决充分性.md)后全量离线回归通过 212 项。加入[备用密钥切换测试](../测试/补充复测/04-检索额度与备用密钥切换复测.md)后共 **220 项，全部通过**。此前[新闻要素索引](../测试/补充复测/01-新闻要素索引与协作流程.md)、[临时仓库配置](../测试/补充复测/02-临时图片仓库配置.md)分别对应 173、181 项。第 6 阶段实测版当时通过 167 项。

运行前按第二节创建本地配置。只做离线回归时可以保留空模板，首次运行逐项按回车跳过密钥输入。下列命令不调用付费接口，也不发布图片。最后一项需要 Node.js。

```powershell
# 全量离线回归
.\venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -p "test_*.py"

# 只检查新闻要素索引及两轮协作
.\venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -p "test_fact_index.py"

# 模拟 GitHub 上传、校验和清理，不会发布图片
.\venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -p "test_temporary_host.py"

# 分别检查同源分组与证明范围、工具报告、主备额度切换
.\venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -p "test_provenance.py"
.\venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -p "test_tool_reporting.py"
.\venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -p "test_serper_access.py"

# 检查前端脚本、分组依据、工具状态与旧记录兼容性
node tests/test_source_display.cjs
```

在无交互的 PowerShell 终端使用空模板时，可以显式向配置提示传递空行。

```powershell
1..8 | ForEach-Object { '' } | .\venv\Scripts\python.exe -X utf8 -m unittest discover -s tests
```

- 密钥只写在 `config/api_keys.yaml`，不要写进代码或提交到版本库。
- 修改代码后建议先跑一次 `python -c "import factcheck.fact_checker"` 确认导入无误。
- 详细流程、各轮反馈字段和故障排查见[架构与流程实现](../架构与流程实现.md)。
