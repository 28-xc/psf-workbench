# PSF 研究流程

PSF 将数学问题变成基于 Lean 的可复验研究任务。Pilot 负责界定问题、设计路线和语义审查，Sailor 负责编写和修复 Lean 证明。

```mermaid
flowchart TD
    A["在 PSF 工作台新建研究<br/>输入题目与参考资料"] --> B["后端保存课题并排队"]
    B --> C["Pilot 界定原题<br/>明确假设、量词与结论"]
    C --> D["Sailor 写成 Lean 命题<br/>Lean 检查类型后冻结目标"]
    D --> E["Pilot 规划证明或证伪路线<br/>参考文献、已验引理和有限计算"]
    E --> F["Sailor 写 Lean 证明<br/>独立引理可并行验证"]
    F --> G{"Lean 接受候选证明？"}
    G -->|"给出诊断"| F
    G -->|"当前路线无进展"| E
    G -->|"通过"| H["按实际依赖独立重建证明"]
    H --> I{"独立 Pilot 确认结论与原题一致？"}
    I -->|"通过"| J["记录已证明或已证伪<br/>保存中文论证、Lean 源码和审计"]
    I -->|"有语义偏差"| K["保留证据，标记尚未解决"]
    B -.-> S[("SQLite 和课题文件<br/>状态、断点和证据")]
    F -.-> S
    J -.-> S
```

研究主流程由 [`Research.run()`](../studio/engine.py) 串起。Lean 验证由 [`Kernel`](../studio/kernel.py) 执行，会话证据由 [`review.py`](../studio/review.py) 核对。前端从本地 API 读取课题状态和事件。
