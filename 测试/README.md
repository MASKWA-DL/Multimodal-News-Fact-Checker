# 测试与验收记录

**项目组已完成第 0 至第 6 阶段的验收。** 本次登记覆盖各阶段实际交付的功能、测试和改进，以及最终效果验证结果。各轮报告保留当时发现的问题和测试数据。

[最终效果](第6阶段-效果验证/效果验证报告.md) · [开发集 100 条](开发集100条/样本.csv) · [测试集 200 条](测试集200条/样本.csv) · [评分记录](第6阶段-效果验证/评分记录/) · [离线复核](第6阶段-效果验证/效果验证报告.md#离线复核与验收)

**第 5 阶段检查功能修复，第 6 阶段验证系统效果。** 前者统计用例是否通过，后者用 200 条测试样本计算准确率和宏平均 F1。反搜异常补测单独列出，不替换主测结果。

**验收后的架构调整**　2026-12-29 完成[新闻要素索引与协作流程复测](补充复测/01-新闻要素索引与协作流程.md)及[临时图片仓库配置复测](补充复测/02-临时图片仓库配置.md)。两次功能检查单独记录，不改变下表的验收范围和第 6 阶段成绩。

| 阶段 | 验收内容 | 验收记录 | 对应提交 |
|---|---|---|---|
| [0 · 基础流程跑通](第0阶段-基础流程跑通/) | 图文核验、结果留档和三轮修复 | [已验收](第0阶段-基础流程跑通/05-阶段验收报告.md) | [`161e0a6`](https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker/commit/161e0a6453e5483f8bd9c552068ae8c7acb8ccbc) |
| [1 · 规范输入与数据结构](第1阶段-规范输入与数据结构/) | 输入校验、样本标识、图片反查和三轮修复 | [已验收](第1阶段-规范输入与数据结构/05-阶段验收报告.md) | 代码 [`d4c317e`](https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker/commit/d4c317ee453e2f976badc9dea3396f764c7cbc97)，报告 [`7865231`](https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker/commit/78652310c9752420db22559267bc02f27de2228b) |
| [2 · 证据质量检查](第2阶段-证据质量检查/) | 文字证据检查，[第一轮](第2阶段-证据质量检查/02-第一轮测试报告.md)发现 5 类问题，[第二轮](第2阶段-证据质量检查/04-第二轮测试报告.md)发现 3 个问题，共三轮修复 | [已验收](第2阶段-证据质量检查/07-阶段验收报告.md) | [`20023e9`](https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker/commit/20023e977a71231522df62a88d90f9d54e4855dc) |
| [3 · 判断与核验报告](第3阶段-判断与核验报告/) | 四类判断、多主张汇总、异常处理和报告生成。五轮修复后完成[第六轮复测](第3阶段-判断与核验报告/12-第六轮复测报告.md) | [已验收](第3阶段-判断与核验报告/13-阶段验收报告.md) | [`eea353a`](https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker/commit/eea353a90056f349f332a204fc043c5ceaec3d47) |
| [4 · 可视化前端](第4阶段-可视化前端/) | 图文输入、实时进度、报告下载和历史回放 | [已验收](第4阶段-可视化前端/01-阶段验收记录.md) | 前端初版 [`719820b`](https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker/commit/719820ba849be8918aafc08de19527f7078a4d61) |
| [5 · 修改调整](第5阶段-修改调整/) | 12 月 20 日[初测](第5阶段-修改调整/01-第一轮功能测试报告.md)，21 日[复测](第5阶段-修改调整/02-第二轮功能复测报告.md)，22 日完成收尾 | [已验收](第5阶段-修改调整/03-问题修复与收尾记录.md) | 修复 [`43fa2b3`](https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker/commit/43fa2b3f030f0c989581e8a9bbd46727fe9e8888)，复测 [`bac6c8a`](https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker/commit/bac6c8a1b0f50c955b92c0a7018be8ae7f4dfc22) |
| [6 · 效果验证](第6阶段-效果验证/) | 测试集判对 123/200，准确率 61.5%，宏平均 F1 为 0.577 | [已验收](第6阶段-效果验证/效果验证报告.md#离线复核与验收) | 程序 [`b6221c8`](https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker/commit/b6221c8997d574732c4100f3059da2ef526b8ec2)，成绩 [`e68a97d`](https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker/commit/e68a97db774bb640ccc02b25e74aa9910b79d789) |

**2026-12-25 验收登记。** 表中链接指向各阶段的历史交付版本。第 0 至第 3 阶段的部分测试与修复记录在 [`719820b`](https://github.com/MASKWA-DL/Multimodal-News-Fact-Checker/commit/719820ba849be8918aafc08de19527f7078a4d61) 中补充归档。

文件名前的数字表示阅读顺序，标题中的“第几轮”表示该阶段的测试或修复轮次。

两个样本目录只放 `样本.csv` 和本地 `images/` 配图。表中只有编号、主张和配图路径。参考标签与数据来源见[样本说明](../验证样本/README.md)，调试过程见 [ADR 第六章](../ADR.md#第六章-开发集调试记录)。
