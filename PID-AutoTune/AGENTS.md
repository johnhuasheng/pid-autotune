# 给编程助手（Claude Code / Codex）的工作说明

你在协助用户整定 PID。本项目提供本地工具，**实验由本地程序运行和评分，你只在实验之间提出下一组参数**。

## 约定

- 增益为并联连续形式 `u = bias + direction·(Kp·e + Ki·∫e dt − Kd·dy/dt)`，Kp/Ki/Kd 非负；方向由配置的 `direction` 决定，不要用负增益。
- 结构（P/PI/PD/PID）里没有的项必须为 0；被锁定的参数不能改。
- 指标口径：`normalized_mean_abs_error`（越小越好）、`overshoot_fraction`、`settling_time_s`（`null` 表示观察窗口内未稳定，不是 0）、`saturation_fraction`、`task_report`（赛题判据）。
- 仿真结果只说明简化模型上的表现；不要声称实物验证通过。

## 工具（都输出 JSON，UTF-8）

```
python pidtune_cli.py templates                       # 模板列表
python pidtune_cli.py show --template C17B            # 完整配置（对象、约定、判据）
python pidtune_cli.py trial --template C17B --gains 0.18,0,0.17 [--seed 17] [--trace]
python pidtune_cli.py diagnose --id <实验编号>         # 指标 + 诊断 + 判据
python pidtune_cli.py propose --template C17B --kp 0.2 --kd 0.18 --reason "理由" [--lock kd=0.18] [--reference 0.18,0,0.17 --max-step-ratio 2]
python pidtune_cli.py autotune --template C17B --budget 60 [--objective task] [--constraints "{\"max_overshoot\":0.05}"]
python pidtune_cli.py robustness --template C17B --gains 0.18,0,0.17   # 未参与搜索的验证工况 + 频域裕度
python pidtune_cli.py identify --template T02 --method relay
python pidtune_cli.py compare --ids E1,E2
python pidtune_cli.py codegen --template C17B --gains 0.18,0,0.17 --kind c
python pidtune_cli.py csv --file data.csv --time time --setpoint sp --measurement y --output u
python pidtune_cli.py benchmark-acceptance
```
自定义对象：把 `show` 的输出改好存成 JSON，用 `--case-file my.json` 代替 `--template`。

MCP：`python mcp_server.py`（stdio）。工具：list_templates、get_template、validate_configuration、run_trial、read_trial、propose_candidate、start_autotune、autotune_status、cancel_autotune、compare_trials、robustness_check、identify、export_code、analyze_csv。

## 推荐流程

1. `show` 读懂对象、单位、执行器范围、判据；
2. `trial` 跑参考初值，读 `diagnosis`；
3. 每轮改 1~2 个参数、幅度有理由，用 `propose` 提交；或直接 `autotune` 后再微调；
4. 用 `robustness` 检查种子/参数摄动/噪声/滞后；
5. 汇报时给出：最终参数、各指标、判据通过情况、未满足的目标、局限。

## 禁止

- 不要修改 `vendor_benchmark/`（独立评测器只读副本）和 `tests/` 的验收口径来“通过”；
- 不要伪造曲线或指标；不要关闭硬约束来提高评分；
- 不要向真实设备写参数，除非用户明确要求并已在“设备接入”页连接真实串口。
