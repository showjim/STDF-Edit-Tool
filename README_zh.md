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

![按 leakage 筛选出 Site 2 上失效的 PTR 记录，同时保留原始记录号](img/find-failures.png)

想看上下文时，点 **Show in file** 就能切回原文件查看前后相邻的记录；看完点 **Back to results** 直接回到刚才的筛选结果和选中位置，省得重搜。点 **Clear** 可清空所有筛选条件。

几点说明：界面里显示 **Not stored** 代表原文件本身没存这个字段，并不等于 `0`；继承自前文的单位会直接标明来源。如果遇到没扫完的文件或损坏的 gzip 压缩包，软件会自动以只读模式打开，恢复出来的数据也会标注未经校验。

## 查看单次 DUT 测试

文件索引完成且没有恢复警告后，选中 PIR、PRR、PTR、MPR、FTR 或 STR，点 **Show DUT**。只读窗口会按 Head 和 Site 找到本次测试的 PIR 和 PRR，排除其他 Site 穿插的记录。**No test records logged** 表示文件里没有这次测试的明细，不代表测试通过。

- 选中最多 10,000 行，按 `Ctrl+C`、`Ctrl+Insert` 或点 **Copy rows**。直接粘贴到 Excel 时，Head/Site 不会变成日期，`PART_ID` 的前导零也会保留。粘贴到文本编辑器时，各列用制表符分隔。两种格式都包含表头和原始记录号。
- 双击一行或点 **Show in file** 查看原始字段。按 `Esc` 关闭窗口，原来的选中位置不变。

## 编辑并另存副本

文件索引完成后，勾选 **Enable editing** 进入编辑模式。目前支持修改 MIR、MRR、WRR、PRR 里的描述信息，也支持对 DTR 备注做增删改（单条最多 255 个可打印 ASCII 字符）。为保证测试数据不被篡改，测量值、Limit、ID、Bin 以及测试结果全部锁定，无法修改。

![编辑 DTR 5 时的界面，包含两处待保存改动、Undo 以及 Review and save copy 按钮](img/edit-text.png)

编辑过程中，表格始终显示原文件内容方便对照。改错了可以点 **Undo** 撤销，改完点 **Review and save copy** 就能集中核对所有改动。另外，删 DTR 之前最好确认一下里面有没有带诊断信息。

![核对界面展示 DTR 的原文与修改后内容、新增备注以及 Save new copy 按钮](img/review-changes.png)

确认无误后，点 **Save new copy** 并输入新文件名即可导出（文件名以 `.gz` 结尾会自动压缩）。写入完成后工具会自动校验新副本，绝不会覆盖已有文件。

[开发者文档：架构设计、Python 示例、测试与打包](doc/viewer-design.md)