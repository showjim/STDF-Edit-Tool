[English](README.md) | 简体中文

# STDF Edit Tool

离线查看 STDF V4 和 V4-2007.1 文件，排查失败测试项，并在**新副本**中编辑备注。原文件始终保持只读。

![选中第 13 条记录：Site 2 上测试项 1100 失败，右侧面板显示存储的结果和标志位](img/viewer-overview.png)
*示例数据：测试项 1100 在 Site 1 通过，在 Site 2 失败。*

## Windows 上运行

**便携版（ZIP）：** 解压整个文件夹后运行 `STDF-Edit-Tool.exe`。同目录下的 `_internal` 文件夹不要删或移走，不需要安装 Python。

**从源码运行：** 在 PowerShell 中使用 Python 3.11 或更高版本：

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\stdf-edit-tool.exe
```

## 查看与搜索

1. `Ctrl+O` 打开 `.std`、`.stdf` 或 `.gz` 文件，点选任意记录可在右侧查看字段。
2. `Ctrl+G` 按原始记录号跳转，在筛选状态下同样有效。
3. `Ctrl+F` 搜索字段值。勾选 **Include field names** 可以搜索字段名（如 `SITE_NUM`）。

**试一下：** 打开 [sample_stdf/demofile.stdf](sample_stdf/demofile.stdf)，选择 **PTR**，勾选 **Failures only** 并点击 **Find**，会找到 108 条结果。之后可以按 test、head、site、part ID 或 bin 继续过滤。

![按 leakage 过滤后返回 Site 2 上失败的 PTR 记录，同时保留原始记录号](img/find-failures.png)

点击 **Show in file** 可定位到原文件中的前后记录；点 **Back to results** 回到刚才的筛选结果和选中项，不用重新搜；点 **Clear** 清空所有过滤条件。

界面里的 **Not stored** 表示原文件未写入该字段，不是 `0`。继承来的单位会标出数据来源。未扫描完或损坏的 gzip 文件仅支持只读打开，恢复出的数据未经校验。

## 编辑副本

索引完成后，勾选 **Enable editing** 进入编辑模式。可以修改 MIR、MRR、WRR 或 PRR 中的描述字段，也可以新增、修改或删除 DTR 备注，上限为 255 个可打印 ASCII 字符。测量值、Limit、ID、Bin 和测试结果默认锁定，不能改动。

![正在编辑 DTR 5，显示两处待保存改动、Undo 以及 Review and save copy 按钮](img/edit-text.png)

编辑时表格仍显示原文件内容。可以用 **Undo** 撤销，或者点 **Review and save copy** 集中检查所有改动。删除 DTR 前留意一下里面有没有诊断信息。

![审阅界面显示 DTR 的原文与修改后内容、新增备注以及 Save new copy 按钮](img/review-changes.png)

点 **Save new copy** 输入新文件名（填 `.gz` 后缀会自动压缩）。保存后程序会校验新副本，不会覆盖已有文件。

[开发者文档：架构设计、Python 示例、测试与打包](doc/developer-guide.md)