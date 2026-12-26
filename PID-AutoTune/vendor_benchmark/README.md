# 独立合成仿真基准

12 个案例、4 种模型：一阶（可含输入滞后）、低阻尼二阶、位置（惯性+阻尼）、非线性出流水箱。全部为自建简化模型，默认采用归一化单位，无真实测量或实物验证。

程序需要 Python 3.10 或以上的标准库，不依赖 NumPy / SciPy / MATLAB / API。脚本是参数评测器：输入指定 PID，输出曲线与指标；它没有自动调参算法，软件实现者需另写搜索与任务调度。

## 运行

```powershell
python -m unittest -v test_benchmarks.py
python benchmark_runner.py --case all --seed 0 --output .\results
python benchmark_runner.py --case T01 --gains "0.2,0,0" --output .\weak_initial
python benchmark_runner.py --case F01 --seed 17 --output .\noise17
```

复制到开发项目的测试目录后运行，避免修改本资料包。每次输出会写 CSV 和 summary.json；请使用不同输出目录保留比较结果。

## 实现约定

- 固定 dt，目标在 step_time 从 initial_y 跳到 target；模型状态初值由案例给出。
- RK4 积分；dt 为固定步长；延迟必须为 dt 的整数倍。没有实现自适应步长、通信抖动或完整离散延迟插值。
- 位置模型没有完整机械机构，水箱使用简化平方根出流；未实现真实热容、多轴、磁悬浮、倒立摆或无人机动力学。
- PID 为并联连续增益离散实现，积分乘 dt，微分除 dt；测量侧微分和一阶滤波；条件积分抗饱和；direction 显式给出。
- 输入死区使用 sign(u)*max(abs(u)-deadband,0)；T02/N01 的延迟作用于输入。测量噪声控制路径可见，评分使用仿真真值并在结果注明。
- dt 是采样时刻；CSV 的输出 u 在该采样后作用于下一段积分。实验时长内记录 N 个采样点，最后时刻为 duration-dt。
- M02 的参考报告是全窗口汇总；正式软件还需增加扰动之后单独的恢复指标。

## 指标

IAE=sum(abs(error))*dt；RMSE=sqrt(mean(error^2))；归一化平均绝对误差=mean(abs(error))/abs(target-initial)；尾段为有效阶跃窗口最后 10% 样本；超调按阶跃方向计算。

调节时间采用误差带和最短保持时长。未观察到持续进入带内返回 null。返回数值表示有限窗口中的观察，不证明未来稳定。结果 status=completed 只代表模拟完成，不意味着参数合格或调参成功。

## 已有参考结果

`../06_示例数据/baseline_seed0/` 来自本脚本实际执行，使用 cases.json 的 baseline_gains。没有搜索，没有 AI，没有宣称参考参数最优。

新增优化器应调用此评测器或兼容的独立实现。按验收文档进行弱初值对比、不同噪声种子、参数变体和不可达目标诊断。不能以读取本包参考曲线代替运行模型。
