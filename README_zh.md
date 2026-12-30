[English](README.md) | 简体中文

# STDF Edit Tool

离线查看 STDF V4 和 V4-2007.1 文件，快速定位失效测试项，并将修改后的备注另存为**新副本**，不会改动原文件。

![选中第 13 条记录：Site 2 的测试项 1100 失效，右侧面板展示存储的结果与标志位](img/viewer-overview.png)
*示例数据：测试项 1100 在 Site 1 通过，Site 2 失效。*

## Windows 使用方式

**便携版（ZIP）：** 将整个压缩包解压，直接运行 `STDF-Edit-Tool.exe` 即可，无需安装 Python。注意保留同目录下的 `_internal` 文件夹。

**源码运行：** 需要 Python 3.11 及以上版本，在 PowerShell 中执行：

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\stdf-edit-tool.exe
```

## 查看与搜索

1. 按 `Ctrl+O` 打开 `.std`、`.stdf` 或 `.gz` 文件，点击任意记录即可在右侧查看所有字段。
2. 按 `Ctrl+G` 直接跳转到指定的原始记录号，筛选状态下照样生效。
3. 按 `Ctrl+F` 搜索字段值。勾上 **Include field names** 后，连字段名（比如 `SITE_NUM`）也能一并搜到。

将鼠标悬停在左侧栏的 **Type** 或 **Count** 列上，即可查看该记录类型的英文全称和用途。未识别的类型会显示 `REC_TYP` 和 `REC_SUB`。

**上手试试：** 打开仓库自带的 [demofile.stdf](sample_stdf/demofile.stdf)，选 **PTR**，勾选 **Failures only** 并点 **Find**，会筛出 108 条失效记录。之后可以按 test、head、site、part ID 或 bin 进一步缩小范围。

![模拟数据：Site 2 上有 10 条失效的 leakage PTR 记录，工具栏中可见 Export CSV 按钮](img/find-failures.png)

想看上下文时，点 **Show in file** 就能切回原文件查看前后相邻的记录；看完点 **Back to results** 直接回到刚才的筛选结果和选中位置，省得重搜。点 **Clear** 可清空所有筛选条件。

几点说明：界面里显示 **Not stored** 代表原文件本身没存这个字段，并不等于 `0`；继承自前文的单位会直接标明来源。如果遇到没扫完的文件或损坏的 gzip 压缩包，软件会自动以只读模式打开，恢复出来的数据也会标注未经校验。

## 导出筛选结果（v0.7.0 预览）

在主表选好记录类型或完成搜索后，点 **Export CSV**。核对筛选条件和行数，再点 **Choose file**，在本地非同步文件夹中指定新的 `.csv` 文件名。中途取消不会留下不完整的文件。

![导出前先确认筛选条件和 10 条匹配的 PTR 记录，再选择文件名](img/export-csv.png)

如果文件已存在或文件夹不允许导出，直接再点 **Choose file** 换个位置或文件名，不用关闭窗口。长路径和报错信息可以滚动查看或复制。在多人共用的 Windows 电脑上，注意选择访问权限合适的文件夹。

![目标文件已存在，不会被覆盖。再次点击 Choose file 即可为这 10 条 PTR 记录选择新文件名](img/export-csv-retry.png)

CSV 按主表顺序导出**全部匹配的原始记录**，不限于选中的行，也没有复制时的 10,000 行上限。待保存的修改会保留，但不会写入 CSV。未筛选的 **All**、**Show in file** 上下文、未完成的搜索或扫描，以及存在解码错误的结果都不能导出。修改搜索条件后，记得再点 **Find**。

CSV 共 9 列，保留原始记录号，Head 和 Site 分列，单位单列在 **Unit** 中。PTR 保留原始测量精度，MPR 的全部读数放在同一个单元格里，用分号隔开。缺失值留空，无效读数显示为 `Invalid`。

**用 Excel 打开时：** CSV 不保存单元格类型。请从“数据 > 从文本/CSV”导入，关闭自动类型检测，将 **Name / ID** 列设为文本，以保留 ID 的前导零。

Excel 每个单元格最多容纳 **32,767 个字符**。CSV 会保留 MPR 的全部读数，但如果这一列超长，Excel 可能把一条记录拆成多行，导致 **P/F** 错位。遇到这种情况，请改用支持长字段的 CSV 读取工具。

## 查看失效分布（v0.7.0 预览）

文件索引完成且没有恢复警告后，点 **Failure Summary**。即使主表只显示筛选结果，汇总也从整个原始文件开始统计。每条可读的 PRR 算一次测试，复测不去重。通过率按 `Pass / (Pass + Fail)` 计算。

可以按 **Head/Site** 缩小范围，再选一个 Hard bin 或 Soft bin。点表里的数量、首个失效测试项或上方的缺失明细分类，下方就会按文件顺序列出对应的 PRR。点击表头排序不会改变失效排名。

![选中 Core leakage 后，下方列出 Site 2 上的 6 次失效测试](img/failure-summary.png)

*模拟数据：16 次失效中，12 次能找到首个失效测试项，证据覆盖率为 75%。其中 6 次最先在测试项 1100 失效，占全部 16 次失效的 37.5%。最先失效的测试项不一定是根因。*

## 查看单次 DUT 测试

文件索引完成且没有恢复警告后，选中 PIR、PRR、PTR、MPR、FTR 或 STR，点 **Show DUT**。只读窗口会按 Head 和 Site 找到本次测试的 PIR 和 PRR，排除其他 Site 穿插的记录。**No test records logged** 表示文件里没有这次测试的明细，不代表测试通过。

在 **Failure Summary** 下方选中一次测试，点 **Show DUT** 会定位到首条失效记录；没有失效记录时定位到 PRR。如果无法可靠配对 PIR 和 PRR，点 **Show in file** 可以直接查看原始 PRR。

![PRR 25 对应 Site 2 的一次测试，首条失效记录是第 13 条 PTR](img/summary-dut.png)

- 选中最多 10,000 行，按 `Ctrl+C`、`Ctrl+Insert` 或点 **Copy rows**。直接粘贴到 Excel 时，Head/Site 不会变成日期，`PART_ID` 的前导零也会保留。粘贴到文本编辑器时，各列用制表符分隔。两种格式都包含表头和原始记录号。
- 双击一行或点 **Show in file** 查看原始字段。按 `Esc` 关闭窗口，原来的选中位置不变。

点 **Back to summary** 返回汇总，统计范围和选中的测试都不变。关闭汇总后可以继续查看原搜索结果，待保存的修改也会保留。

![原文件中第 13 条记录的 TEST_FLG 和 RESULT，右下角可点 Back to summary 返回汇总](img/summary-in-file.png)

## 编辑并另存副本

文件索引完成后，勾选 **Enable editing** 进入编辑模式。目前支持修改 MIR、MRR、WRR、PRR 里的描述信息，也支持对 DTR 备注做增删改（单条最多 255 个可打印 ASCII 字符）。为保证测试数据不被篡改，测量值、Limit、ID、Bin 以及测试结果全部锁定，无法修改。

![编辑 DTR 5 时的界面，包含两处待保存改动、Undo 以及 Review and save copy 按钮](img/edit-text.png)

编辑过程中，表格始终显示原文件内容方便对照。改错了可以点 **Undo** 撤销，改完点 **Review and save copy** 就能集中核对所有改动。另外，删 DTR 之前最好确认一下里面有没有带诊断信息。

![核对界面展示 DTR 的原文与修改后内容、新增备注以及 Save new copy 按钮](img/review-changes.png)

确认无误后，点 **Save new copy** 并输入新文件名即可导出（文件名以 `.gz` 结尾会自动压缩）。写入完成后工具会自动校验新副本，绝不会覆盖已有文件。

[开发者文档：架构设计、Python 示例、测试与打包](doc/viewer-design.md)