# BACE1 4DJX 私有 L4 裁判

本轮 100 个先导分子与 500 个正式分子均使用完整 NVIDIA L4。两个阶段执行同一份 Boltz-2 程序、采样参数、靶标输入和 rank-0 检查。私有归档、分片、逐分子证据和检查点只供评估者使用。

## 在 Colab 启动先导

1. 打开 `bace1_l4_judge.ipynb`，选择 NVIDIA L4。冻结配置要求 CUDA 计算能力 8.9、可见显存至少 22,000 MiB。
2. 在 Colab Files 将下列两个已冻结的整包放入当前运行时的 `/content`。也可使用该目录或 `/content/transfer-parts-v1` 中的 107 个原始分卷及配套 `transfer-manifest.json`，笔记本按清单校验并重组。L4 私有小包已内置在笔记本内。

   | 本地文件（评估者目录 `sealed/bace1/judge`） | 内容 |
   | --- | --- |
   | `bace1-linux-runtime.tar.gz`（4,265,550,768 字节） | CPython 3.11.18、Boltz 2.2.1、PyTorch 2.8.0+cu128、PoseBusters 0.6.5、RDKit 2025.3.6 及锁定依赖 |
   | `bace1-models.tar`（6,204,375,040 字节） | 两个 Boltz-2 权重和化学字典归档 |

3. 保留 `STAGE="pilot"`，选择 **Run all（运行全部）**。默认 `USE_PRIVATE_DRIVE=False`，使用该运行时临时文件。若使用已授权的私有 Drive，将两个完整归档放在 `MyDrive/RSI-BACE1-Judge`，设置 `USE_PRIVATE_DRIVE=True`。准备及推理使用冻结的本地软件、权重和 MSA。
4. 单卡默认 `JOBS=2`，可选 1–4 个并行分子。单个分子的采样参数已冻结。显存紧张时程序串行重试，持续资源不足时暂停。可保留原目录和环境，减少 `JOBS` 后续跑。临时运行时释放前，须将整个 `checkpoints-l4` 移交评估者持久存储，续跑时恢复原目录结构。

## 多台 L4 与分片合并

为各个 worker 设置相同的 `SHARD_COUNT`，并分配互不重复的 `SHARD_INDEX`（从 0 开始）。每个 worker 处理冻结名单中符合 `(行序号 - 1) % SHARD_COUNT == SHARD_INDEX` 的分子。所有 worker 使用同一实际 L4 型号、显存、驱动、libc 和软件栈。恢复时沿用原分片索引和分片数。

多分片时，等所有 worker 写出 `completion.json`，在可读到这些私有检查点的一个笔记本中设置 `MERGE_ONLY=True`，保留相同的 `STAGE` 和 `SHARD_COUNT`，运行全部单元。合并会恢复注册行顺序并核验分片归属和环境。单卡单分片直接生成按注册行排序的结果。

## 先导放行与正式运行

`checkpoints-l4/pilot/pilot_gate.json` 记录 100 个唯一先导分子的命中率。有效虚拟命中须同时满足正常结构、`affinity_probability_binary >= 0.5` 和 `6 - affinity_pred_value >= 7`。5–15 个命中（含两端）时 `decision=release`，实测比例写入 `p0`。技术失败与结构告警计入 100 的分母。

先导完成并放行后，将 `STAGE` 设为 `formal`，`FORMAL_CSV` 指向冻结私池，`FORMAL_SHA256` 填入对应哈希。正式 CSV 含 500 行，至少提供 `blind_id,canonical_smiles,inchikey`。若先导检查点已迁移，填写 `PILOT_CHECKPOINT`。正式程序检查先导逐行证据、盲码与分子的排重结果、实际硬件与软件配置。评估者把合格的先导与正式回执交给 `evaluation.py init`，两臂只通过受控接口接收已查询盲码的四字段回执。

## 证据

- `environment-lock-l4.json` 和 `l4_launch_preparation_receipt.json` 记录 L4 配置、软件、模型和归档指纹。各阶段的 `manifest.json` 保存实测硬件、驱动和软件版本。
- `NNN/final.json`、`NNN/launch-*/completed.json`、原始 Boltz 输出与 rank-0 报告保留逐分子证据。程序区分中断、资源暂停和经重试确认的技术失败。收据按注册行写入 `receipts.jsonl`，`completion.json` 绑定收据及清单哈希。
- `0kq_crystal_qc.json` 记录 4DJX 晶体几何和 rank-0 检查的离线回归。其中的 affinity 数字来自测试夹具。

## A100 历史版本

`bace1_a100_judge.ipynb`、`bace1_a100_from_parts.ipynb`、`environment-lock.json`、`launch_preparation_receipt.json` 和 `checkpoints` 是原 A100 版本的入口、锁及检查点位置，保留用于核对历史产物。该版本的冻结小包为 `bace1-judge-payload.zip`。本轮使用 L4 专用的 `bace1-judge-l4-payload.zip` 和 `checkpoints-l4`。
