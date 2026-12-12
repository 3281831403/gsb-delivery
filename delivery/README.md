# 换框接合交付包（hoop_join）

刺绣工位半幅已绣、换用更大绷框后的**后段花样**交付。核心原则：

> 由**原 pyembroidery 输入**与**新工位真实读回**交叉核对生成后段；
> 任一原落针在实物账中**只记真实一份**；全部结论可按**原编号逐项复查**。

## 目录

```
delivery/
├── hoop_join/              接合核心库
│   ├── geometry.py         最小坐标刻度（tick）与近允许刻度容差
│   ├── ledger.py           实物账（每原编号恰一份，空移永不计实物）
│   ├── reconcile.py        双真实读取器交叉核对 + 权威完工清单恢复
│   └── builder.py          后段构建、必要空移、接合冲突、死段、放大约束
├── scripts/
│   ├── make_fixtures.py    生成夹具（原花样 + 两机真实读回 + 清单/对齐规格）
│   └── run_join.py         主管线：核对 → 建后段 → 双格式写出 + 审计
├── tests/test_hoop_join.py 19 项验收测试
└── fixtures/ 与 output/    输入夹具与交付产物（运行后生成）
```

## 两台机器的真实差异（均取自仓内 pyembroidery 的实际行为）

| | 机器 A（旧工位） | 机器 B（新工位，大绷框） |
|---|---|---|
| 格式 | DST | G-code |
| 最小刻度 | 0.1 mm（内部单位 1） | 1 mm（内部单位 10，物理轴分辨率） |
| 空移语义 | `DstReader` 区分 STITCH/JUMP | `GcodeWriter` **丢弃 JUMP/TRIM**，`GcodeReader` 把所有 G00/G01 读成 STITCH |
| 夹具对齐许可 | 0 | 2（内部单位，见 `alignment_spec.json`） |

近刻度匹配半径 = 半个 tick（量化误差上界）+ 夹具对齐许可。机 B 即
`0.5×10 + 2 = 7` 个内部单位。坐标统一在 pyembroidery 内部单位（1/10 mm）。

## 场景如何对应任务要求

夹具（`make_fixtures.py`）显式构造了全部验收点：

1. **近允许刻度**：机 B 把 (155,122)→(160,120)、(520,188)→(520,190) 等
   1mm 量化，读回偏差落在近刻度容差内仍匹配回原编号，并打 `near_tick` 标记。
2. **跨出去又回来的叶片**：叶尖 i13 跨出旧框边界（x>600），i17 回到
   重叠区并贴近完工针 i7（间距 4.47 < 允许最小针距 8）→ 报告**接合冲突**，
   不静默改针。
3. **重复下发**：原编号 i6 被机器 A 记录两次；实物账只记一份，佐证保留两条。
4. **一组无可用续接**：色段 2（i26/i27）全部落在完工针包围盒内、新框
   不可达，判为死段，整体不输出、登记 `dead_color_blocks`，绝不伪造落针。
5. **两种真实读取器独立复读**：后段同时写 DST 与 G-code，分别由
   `DstReader`、`GcodeReader` 复读，落针在各自刻度内一致。

两类现场损坏的处理：

- **删了应保留的针（i4）**：读回文件缺失，但权威完工清单
  `completion_manifest.json`（控制器针次账，"实际完成状态可查"）记录其
  已完成 → 恢复为 done，不重做。
- **空移误认成真实落针**：机 A 把 JUMP(300,170) 读成 STITCH。核对时该点
  匹配到原序列的空移编号 i9，标 `movement_misread`，归入 unclaimed，
  **永不进实物账**。

## 运行

```bash
# 1) 生成夹具（不可信输入，独立目录）
python3 -I delivery/scripts/make_fixtures.py
# 2) 主管线
python3 -I delivery/scripts/run_join.py \
  --original      delivery/fixtures/original_master.json \
  --readback-dst  delivery/fixtures/readback_old.dst \
  --readback-gcode delivery/fixtures/readback_new.gcode \
  --manifest      delivery/fixtures/completion_manifest.json \
  --alignment     delivery/fixtures/alignment_spec.json \
  --outdir        delivery/output
# 3) 验收测试
python3 -I delivery/tests/test_hoop_join.py
```

`-I` 隔离环境，路径全部以参数传入，脚本不在夹具目录内运行。

## 产物（output/）

- `back_segment.dst` / `back_segment.gcode`：两种真实格式的后段；
- `back_segment_master.json`：无损主形态（保留 JUMP/TRIM 语义与坐标）；
- `audit_by_original_index.csv`：**逐原编号**的状态、是否进后段、证据来源；
- `join_report.json`：两读取器汇总、分歧、实物账、接合冲突、死段、峰值位移。

## 放大其它花片的约束

`scale_pending_motifs` 仅放大**接合邻域之外**的待完成花片；接合锚点与
邻域针（含回来的叶针）固定不动；峰值位移不得超过接合容差，超限直接
抛 `ValueError`。即"实际重新解释和峰值受本次接合与待完成范围约束"。
