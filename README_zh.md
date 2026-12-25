[English](README.md) | **简体中文**

# STDF Edit Tool

离线查看 STDF V4 与 V4-2007.1 测试数据文件，快速定位 Fail 测试项，并在**新副本**中安全编辑备注信息——**原始文件全程只读，绝不覆盖**。

![选中第 13 条记录：Site 2 的测试项 1100 失败，右侧面板展示存储结果与标志位](img/viewer-overview.png)
*示例数据演示：测试项 1100 在 Site 1 通过，在 Site 2 失败。*

## 核心特性

* **纯离线运行**：直接打开 `.std`、`.stdf` 及 `.gz` 压缩文件，适配实验室与内网环境。
* **精准定位 Fail**：支持按 Record 类型、测试项、Head、Site、Part ID、Bin 过滤，一键跳回原文件上下文并无缝返回筛选结果。
* **严谨解析规范**：明确区分 **Not stored（未存储）** 与 **0**；继承单位（Inherited units）自动标注来源；面对残缺扫描文件或损坏的 `.gz` 自动降级为只读恢复模式并提示未校验。
* **克制的安全编辑**：锁定所有测试测量值、Limit、ID、Bin 和 Pass/Fail 结果，仅允许在另存的副本中编辑文本描述与 DTR 注释，保存前提供变更核对（Review）与撤销（Undo），写入后自动校验。

---

## Windows 快速开始

### 方式一：绿色便携版（推荐，免装 Python）

1. 前往 [Releases](../../releases) 页面下载最新的 **Portable ZIP** 压缩包。
2. 解压整个文件夹，直接双击运行 `STDF-Edit-Tool.exe`。
3. 请保持同级目录下的 `_internal` 文件夹完整，不要单独移动 `.exe`。

### 方式二：从源码运行

在 PowerShell 中执行（需要 Python 3.11 或更高版本）：

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\stdf-edit-tool.exe
```

---

## 查看与高效排错

常用快捷键：
1. **`Ctrl+O`**：打开 `.std`、`.stdf` 或 `.gz` 文件，点击任意记录即可在右侧查看完整字段。
2. **`Ctrl+G`**：直接跳转到指定的**原始记录号（Original Record Number）**，即使当前处于筛选状态也同样有效。
3. **`Ctrl+F`**：搜索字段值；勾选 **Include field names（包含字段名）** 可直接检索如 `SITE_NUM` 等字段名称。

### 1 分钟上手体验

1. 打开仓库自带的示例文件 [sample_stdf/demofile.stdf](sample_stdf/demofile.stdf)。
2. 选择 **PTR**，勾选 **Failures only（仅看失败项）**，点击 **Find（查找）**，预期会命中 **108** 条失败记录。
3. 可继续按 test、head、site、part ID 或 bin 缩小排查范围。

![按 Leakage 过滤返回 Site 2 上失败的 PTR 记录，并保留原始记录号](img/find-failures.png)

### 上下文跳转与解析细节

* **Show in file（在文件中定位）**：从筛选结果直接跳回原始文件流，查看该条 Fail 前后紧邻的记录上下文。
* **Back to results（返回筛选结果）**：看完上下文后一键回到刚才的筛选列表和选中位置，无需重新搜索。
* **Clear（清除）**：一键清空所有筛选条件。
* **数据保真说明**：界面显示的 **Not stored** 表示原文件未写入该字段（不等于数值 `0`）；单位若为继承值会标明其来源记录。部分扫描未完成或损坏的 `.gz` 文件将自动锁定为只读模式，恢复出的数据会标注为未校验状态。

---

## 安全编辑并另存副本

1. 文件索引完成后，确认开启 **Enable editing（启用编辑）**。
2. 可编辑范围严格限定为非测试数据文本（长度上限 255 个可打印 ASCII 字符）：
   * 修改 **MIR / MRR / WRR / PRR** 中的描述类字段；
   * 新增、修改或删除 **DTR** 文本注释（*注意：删除 DTR 前请先确认其中不包含诊断信息*）。
   * 所有测量值、Limit、ID、Bin 及测试结果全程锁定，不可篡改。

![编辑 DTR 5 时的界面，包含两项待保存修改、撤销按钮以及核对并另存副本入口](img/edit-text.png)

3. 编辑过程中，主表格仍保持显示原始数据，方便随时对照。你可以使用 **Undo（撤销）** 回退操作，或点击 **Review and save copy（核对并另存副本）** 集中审查所有改动。

![变更核对界面：清晰对比 DTR 原文与修改后文本、新增注释，并提供保存新副本按钮](img/review-changes.png)

4. 确认无误后点击 **Save new copy（保存新副本）** 并输入新文件名（以 `.gz` 结尾将自动压缩输出）。工具会对生成的副本执行完整性校验，且**绝不会覆盖任何已有文件**。

---

## 更多文档

* [开发者指南：架构设计、Python 调用示例、测试与打包说明](doc/developer-guide.md) <!-- 请核对 doc/ 下实际文件名 -->