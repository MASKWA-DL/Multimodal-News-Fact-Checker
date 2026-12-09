# 撒哈拉雪景示例

2026 年 12 月 5 日，本地模型对“这张照片展示了 2023 年撒哈拉沙漠覆雪”的主张给出 `SUPPORTED`。复核结论为 **现有证据不足以确认照片拍于 2023 年**。

![仓库原始输入，积雪覆盖橙色沙丘](../../code/in/example/sahara.webp)

## 年份如何发生了变化

模型查询了 `Sahara covered with snow 2023`，检索命中 3 条资料。模型保留的 NASA 来源描述的是 Landsat 8 在 **2018 年 1 月 8 日**对阿尔及利亚艾因塞夫拉附近降雪的观测。摘要环节把该来源写成了与查询词完全相同的文本，其中的 2023 年随后进入了最终裁定。该卫星观测和示例地面照片之间也缺少同图来源记录。[NASA 原文](https://www.nasa.gov/image-article/even-desert/) · [逐次模型调用](model-communication.txt)

## 运行记录

| 项目 | 实测 |
| --- | --- |
| 代码基线 | `5b807450487a` |
| 推理环境 | Python 3.11.17，PyTorch 2.7.1+cu126，RTX 4060 Laptop GPU |
| 模型与流程 | Qwen2-VL-2B-Instruct，本地 BF16，动态核查流程 |
| 证据范围 | 从 4 条预先整理的公开资料摘要中做 TF-IDF 检索 |
| 实际用量 | 1 次检索，7 次带图模型调用，核查耗时 37.6 秒 |

[中文实验报告 PDF](local-report.pdf) · [框架输出](model-report.md) · [原始运行数据](run.json) · [本地检索库](sources.json)

PDF 中的 PowerShell 命令和输出目录记录了实验当时的本机环境。本页链接指向归档在仓库中的结果文件。
