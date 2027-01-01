# 来源名录

这份离线名录用来识别发布机构。核验时读取 [directory.tsv](directory.tsv)，无需网络或额外密钥。当前快照含 **67,022 个不同主机名**，其中新闻媒体 9,415 个、通讯社 470 个。同一家机构可能有多个站点，主机名数量不能当作机构数量。

## 数据从哪里来

| 数据源 | 保留主机数 | 处理方式 |
|---|---:|---|
| [ROR 2.17](https://zenodo.org/records/25205091)（CC0） | 55,425 | 取活跃政府、教育、研究设施、医疗和档案机构的官网，涉及 227 个国家和地区。过滤常见共享托管、明显的机构子页面和多机构共用的主机 |
| [Wikidata](https://www.wikidata.org/wiki/Wikidata:Licensing)（CC0） | 9,445 | 提取有英文名称、官方网址的报纸、网络媒体和通讯社。排除标明终止、地址仅指向子页面或同一主机对应多个条目的记录 |
| [美国联邦域名目录](https://github.com/cisagov/dotgov-data/blob/main/current-federal.csv) | 1,300 | 读取机构和精确的联邦政府域名 |
| [中国政府网部门目录](https://www.gov.cn/home/2023-03/29/content_5748953.htm)和[地方目录](https://www.gov.cn/home/2023-03/29/content_5748954.htm) | 93 | 采用目录中的网站链接和机构名称 |
| [项目补充表](publishers.txt) | 759 | 补充国际组织、新闻出版、公告分发、社交平台、聚合站和图库等常见站点，并校正重叠分类 |

数字已按主机去重。[清单](manifest.json)记录输入地址、文件指纹和分类数量。项目补充表属于站点分类，未逐站审计。公开目录可能缺项、过时或包含错误，不能保证某个页面真实，也不能证明媒体之间相互独立。

## 一篇文章怎么用

程序只匹配完整主机名，忽略大小写、开头的 `www.` 和末尾的点。未登记子域不继承上级身份。页面用途由机构类别、领域相关性、文章类型和正文质量共同决定。

| 标记 | 用法 |
|---|---|
| A | 与主题相符的机构资料，例如航天机构对本次发射的记录 |
| B | 与主题相符的新闻媒体或通讯社报道 |
| C | 一般资料，包括知名媒体刊登的供稿、转载和评论 |
| D | 标题、列表或低权重材料，只作背景 |
| U | 未收录。仍可凭经核对的一手记录支持结论 |

例如，三家媒体转载同一份通稿，可以证明公告存在。要证明事件已完成，还要核对原始记录、独立报道或参与方对实际结果的直接确认。详情见[来源判断代码](../../factcheck/common/provenance.py)。

## 怎样更新

在 `code` 目录执行下列命令。首次下载需要联网，之后可复用同一批原始文件。

```powershell
.\venv\Scripts\python.exe -m scripts.build_authority --inputs out/authority-inputs --fetch
.\venv\Scripts\python.exe -m scripts.build_authority --inputs out/authority-inputs
.\venv\Scripts\python.exe -m unittest discover -s tests -p test_provenance.py
```

[构建脚本](../../scripts/build_authority.py)包含完整的媒体查询语句。重新下载时，动态名录可能发生变化。更新后应检查新增和移除的站点、分类及清单指纹。更换 ROR 版本还需同步更新压缩包地址和包内 CSV 文件名。
