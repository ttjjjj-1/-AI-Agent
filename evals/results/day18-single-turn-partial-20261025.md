# Day 18 单轮部分结果说明（2026-10-25）

`S1 / S2 / B1 / B2 / M1 / M2 / U1 / U2 / H1 / H2` 在修 prompt 后的结果来自一次**失败的全量单轮运行**：进程跑到 `G1` 时终止，未写出 21 行 CSV，内存中的已完成行没有独立 CSV 落盘。

- `S1 / S2 / B1 / B2 / M1 / H1 / H2`：PASS
- `M2`：PASS；独立证据见 `day18-m2-fix-20261025.csv`，工具序列为 `get_device_health_summary(1) + get_device_by_code(A-002) + get_device_health_summary(2)`，`params_ok=True`
- `U1 / U2`：仍为 `known_limitation` FAIL，不计入核心分母
- 结论：这 10 条没有新回归；M2 已通过

该结论同时记录在提交 `5bf516d` 的 commit message 和当轮报告中。剩余 11 条（`G1–G10`、`W1`）后来用分段运行补跑，独立 CSV 为：

- `day18-single-turn-20261025-seg1b.csv`（G4/G5，数据库恢复后有效）
- `day18-single-turn-20261025-seg2.csv`（G6–G10、W1）

本文件不替代完整 21 行 CSV；它只说明前 10 条的证据来源和边界。
