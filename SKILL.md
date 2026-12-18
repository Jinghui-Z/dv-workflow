---
name: dv-workflow
description: riscv-dv 用例生成、Spike 验收、扩展开发与失败定位 workflow；ELF 用例默认要求显式 `--iss spike` preflight 和执行。必须触发：运行或重放 riscv-dv 随机用例，新增/修改 target、testlist、generator test、指令/CSR/特权态/Vector 扩展，新增原生自检定向流、移植 Hypertest 场景到 DV、配置大随机候选和随机物理布局，排查 Python/PyYAML、模拟器编译、UVM randomization、GCC/assembler、Spike/其它 ISS 或 ISS compare 失败，以及 NanHu nanhu_v5_1 用例生成与集成检查。不触发：hyptest 的 ai_test_cases/manual_test_cases/test_point 工作使用 hyptest-workflow；已有 FSDB/VCD/FST 的纯波形分析使用 waveform-debug；纯 RISC-V 知识问答、通用代码 review 或不涉及 riscv-dv 的 RTL debug。
---

# DV Workflow

用于 riscv-dv 的生成、开发和 debug。触发后先确定任务类型，再读取对应 reference；不要把所有资料一次性载入上下文。

将本 `SKILL.md` 所在目录解析为 `DV_WORKFLOW_SKILL_HOME`，将包含 `run.py` 的 riscv-dv 根目录解析为 `RISCV_DV_HOME`。优先采用用户给出的路径，其次从当前工作树发现；命令和文档中不要固化个人绝对路径。

## Cross-Skill Routing

留在 `dv-workflow`：

- 构造 `run.py` 命令，选择 target/test/steps/seed，生成 `.S/.o/.bin`。
- 修改 `target/*`、testlist、SystemVerilog/Python generator、指令模型或 runner。
- 定位生成器编译、UVM constraint、GNU toolchain、ISS 和 trace compare 问题。
- 从 riscv-dv 产物向 RTL testbench 交接 binary、入口、seed 和集成假设。

转其它 skill：

- 修改 hyptest case、注册表或 `test_point/**/*.md`：转 `hyptest-workflow`。
- 已有 FSDB/VCD/FST，目标是 first-bad-cycle、握手、X-state 或协议事实：转 `waveform-debug`。
- riscv-dv 已生成 binary 后出现 NanHu RTL timeout/difftest mismatch：本 skill 先确认生成与编译证据，再把 binary、ELF、seed、命令和 RTL 日志交给对应失败定位流程；不要依据 `TEST PASSED` 宣称 RTL 正确。

## Reference Routing

按任务读取，不要默认加载全部 reference：

- 运行或重放用例：读 `references/repo-layout.md` 和 `references/generation-workflow.md`。
- 只分析已有失败日志：先读 `references/debug-workflow.md`；仅当阶段/产物归属不清时补读 `references/repo-layout.md`，需要构造复现命令时再读 `references/generation-workflow.md`。
- 新增/修改 target、test、指令或架构能力：读 `references/repo-layout.md` 和 `references/extension-development.md`；进入生成验证时再读 `references/generation-workflow.md`。
- 涉及 `nanhu_v5_1` 时补读 `references/nanhu-v5-1.md`。
- 开发、运行或调试 NanHu 定向流、大随机、Hypertest 原生移植或随机物理布局时，读 `references/native-directed.md`。

## Source Priority

结论冲突时按以下顺序：

1. 用户指定的架构规格、平台地址图和明确验收目标。
2. 当前工作树中的 `run.py`、`scripts/`、`src/`、`test/` 和 target 配置。
3. 当前 testlist、实际展开命令、seed 和失败日志。
4. 仓库内设计/覆盖说明。
5. 上游或历史文档、存量用例习惯。

代码和日志必须来自同一工作树与同一次运行。文档与源码不一致时，以源码行为为准并指出差异。

## Non-Negotiables

### Reproduction

- 每次失败都保存：Git revision/dirty 状态、完整命令、target、testlist、test、steps、simulator、ISS timeout、compile/sim options、iterations、batch size、seed 和工具版本。
- 固定 seed 做最小复现。`--seed`、`--start_seed`、`--seed_yaml` 只能选一个；重放 `seed.yaml` 时还要显式恢复原 `--test`、`--iterations` 和 `--batch_size`。
- 不复用含不同 target、`--cmp_opts`、用户扩展或生成器版本产物的输出目录。当前 runner 默认保留输出；为每次实验使用新的 `--output`。
- 先复现，再修改。一次只改变一个变量；每次修改后用同一 seed 回归。

### Stage Boundaries

- 阶段固定为 `gen -> gcc_compile -> iss_sim -> iss_cmp`。先找最早失败阶段，后续阶段缺产物通常只是连带症状。
- 每次构造或执行正迭代且会生成 ELF 的正常用例命令时，都必须显式包含 `--steps gen,gcc_compile,iss_sim --iss spike`，不能依赖 `--iss` 的默认值。必须先用同一选择和参数通过 preflight，再运行 `run.py`；少任一阶段或未执行 Spike 都不能作为最终验收。
- `gen` 是生成入口而非单一实现：SystemVerilog backend 包含 generator 编译和 UVM 仿真；pyflow 运行 Python generator；特殊 `riscv_csr_test` 直接调用 `gen_csr_test.py`。
- SystemVerilog 的 `TEST PASSED` 只证明该次 generator simulation 的 UVM 结果；验收时仍要求 warning/error/fatal 全为零。pyflow 用 Python 完成标记和 `.S` 产物验收，CSR script 用 `.S` 数量验收。三者都不证明 GNU 编译、ISS、NanHu RTL 或架构语义正确。
- `.S` 存在不代表 `.o/.bin` 存在；`.bin` 不携带加载地址。RTL 交接必须同时确认 linker、入口和加载基址。
- 普通 compiler/simulator warning 不单独判失败；SystemVerilog generator report 中非零 `UVM_WARNING` 是例外，当前 test 基类会把它计为失败。其余场景以退出码、明确 error/fatal、缺失阶段产物或 compare verdict 为依据。

### Configuration Integrity

- target 的 `supported_isa`、XLEN、特权级、SATP、CSR 和 testlist 的 `gen_opts/gcc_opts` 必须相互一致。
- `+march`/enable plusarg 决定 generator 可选集合，`-march/-mabi` 决定 assembler 接受集合；两边都要验证，不能用更宽的 GCC ISA 掩盖错误生成。
- `iterations: 0` 的 test 会在 CLI override 前被过滤；`--iterations 1` 不能启用它。复制 testlist 后显式改为非零。
- `--co` 与 `--so` 互斥。`--so` 只可复用相同配置编译出的 simulator executable。
- 自定义 target 在需要 `gcc_compile`/`iss_sim` 时必须显式给出匹配的 `--isa` 与 `--mabi`。
- 会生成 ELF 的正迭代用例不得以 `no_iss: 1` 绕过 Spike。若 Spike 暂不支持目标扩展，应把它作为未完成的工具/用例兼容性问题处理；`--skip-spike-check` 只允许单阶段定位，不能形成验收结论。
- `SPIKE_PATH` 必须指向包含指定 `spike` 可执行文件的目录；preflight 还必须证明该二进制接受 `Zicclsm`。NanHu Spike 运行显式使用 `--iss_timeout 120` 或更大值，preflight 对应传 `--iss-timeout 120`。
- `allow_iss_illegal_instr: 1` 不是 `no_iss`，只能用于明确验证 custom、trigger 或 context CSR trap 的 entry，并且必须同时提供非空 `iss_allowed_illegal_csrs` 12-bit 地址列表。runner 从每条 illegal trap 的下一行读取 `tval`，解码 CSR 指令并逐地址匹配；非 CSR illegal、未列出的 CSR、缺失 `tval` 和重复结束 marker 仍失败。该 entry 的 `description`（或 `iss_illegal_reason`）还必须点名 CSR、原因和预期 trap；preflight 对合规配置报 `SPIKE_ILLEGAL_CSR_ALLOWLIST`，而不是关闭严格检查。命令仍必须包含 `--steps gen,gcc_compile,iss_sim --iss spike`。
- NanHu 普通生成程序若出现 illegal trap，只允许固定结束字 `0x0005006b` 对应的一次，且紧随 trap 的 `tval` 必须为 `0x0005006b`。其它 illegal、缺失/错误 `tval` 或多次 trap 都是 ISS 失败；CSR 兼容性例外也必须按上一条规则显式声明，不能省略 Spike。

### NanHu 定向用例

- 每次新增 NanHu DV 定向用例，都在 `yaml/nanhu_directed.yaml` 追加条目。实现可复用的原生自检流，启用后由 `run.py` 自动加入大随机的候选池，保留原有普通流和历史用例。无需手工维护第二份候选名单。
- 使用现有 `+directed_instr_0=<class>,N` 接口。按场景校验 ISA、启动特权、异常、存储范围和状态恢复。新增流先独立生成，再用 `nanhu_big_random_checked` 混跑，从 Spike 的逐流命中报告确认实际执行。若有特殊前提，在 SV 设置候选条件并使用兼容的自动混跑配置。
- 用例需要外部注入或不可恢复的状态时，记录适用环境和验证边界，先隔离执行。允许安全混跑后再启用对应的自动候选。报告静态注入数、已完成数、跳过数及物理布局记录，不把候选名单当作覆盖证据。

### Editing Discipline

- 修改前搜索相同 group、instruction、CSR、plusarg 和 test pattern，遵循当前 fork 的注册与命名方式。
- 架构扩展不能只加 enum 或 testlist 开关；必须检查注册、约束、汇编文本、encoding、XLEN/group gating、illegal-instruction mask、coverage 和 GCC/ISS 能力。
- 不在架构生成器中伪造平台语义。MMIO responder、PLIC/ACLINT 投递、PMA/coherence、性能/时延和 RTL checker 属于集成环境，必须明确交接。
- 只修改任务所需文件，保留用户的 dirty worktree；不要清理或覆盖已有输出目录。

## Workflow

1. **定界**：识别任务是运行、重放、失败定位、target/testlist 扩展，还是 generator 架构开发。记录 repo root 和验收产物。
2. **读取真值**：按 Reference Routing 读取配置和源码。先运行 `git status --short`，确认工作树与日志对应关系。
3. **执行 preflight**：

   ```bash
   python3 "$DV_WORKFLOW_SKILL_HOME/scripts/dv_preflight.py" \
     --repo "$RISCV_DV_HOME" --target <target> --test <test> \
     --steps gen,gcc_compile,iss_sim --iss spike \
     --iss-timeout <seconds> --simulator <simulator> \
     --seed <seed> --output <new-output>
   ```

   将实际 testlist、seed、iterations、batch size、ISS 以及脚本支持的 `cmp_opts`、`sim_opts`、ISA、ABI 一并传入。`gcc_opts/iss_opts` 不属于 preflight 接口，仍须记录并在实际 `run.py` 命令中保持一致。preflight 有 error 时先修环境/配置，不启动昂贵回归。
4. **运行最小验收**：单 test、单 iteration、固定 seed、新输出目录，正常命令固定为 `python3 run.py --target <target> --test <test> --steps gen,gcc_compile,iss_sim --iss spike --iss_timeout <seconds> --seed <seed> --output <new-output>`。即使 testlist 使用 `allow_iss_illegal_instr: 1`，也必须保留 `--iss spike` 并审阅该 test 的声明 CSR 与 Spike log。
5. **单阶段定位**：只有明确的 `--co` compile-only、真正不生成 ELF 的 generator-only test，或带 `--skip-spike-check` 的诊断可以缩短阶段。诊断结果必须带 warning，修复后仍要回到完整 GNU/Spike 链路。需要审查展开命令时使用 `run.py --debug <command-log>`；该模式只写命令，不执行。
6. **定位失败**：

   ```bash
   python3 "$DV_WORKFLOW_SKILL_HOME/scripts/dv_log_triage.py" <log-or-output-dir>
   ```

   读取首个明确失败签名及建议，再回到对应阶段源码。分类器只提供证据索引，不替代源码分析。
7. **修复或开发**：先写出失败机制和最小修复面，再编辑。架构能力修改遵循 `references/extension-development.md` 的完整性矩阵。
8. **验证**：固定 seed 重跑最小用例；ELF 用例必须完成 generator、GNU assembly/link/objcopy 和 Spike，随后根据改动范围补 objdump、其它 ISS、compare 或相邻 target 回归。
9. **交付**：报告修改文件、真实执行命令、seed、各阶段结果、产物路径，以及未由 riscv-dv 验证的 RTL/平台语义。

## Debug Decision

按下面的首个证据行动：

| 证据 | 所属阶段 | 首要动作 |
|---|---|---|
| `yaml.safe_load`/`YAMLError` 缺失、module/env/command/license 错误 | dependency | 核对同一 Python、依赖导入路径、环境变量和许可证 |
| `compile.log` 中 simulator compile/elaboration error | generator compile | 用首个 error 定位 file:line，先忽略后续 cascade |
| `CNST-CIF`、`Constraints inconsistency`、`Randomization failed` | generator simulation | 固定 seed，缩短指令数，检查相交 constraint 和 group gating |
| UVM warning/error/fatal、timeout、没有 `.S` | generator simulation | 查第一个 UVM 事件及其前置配置打印 |
| assembler `unrecognized opcode`、relocation/link error | gcc_compile | 比较生成 mnemonic 与最终 `-march/-mabi`，再查 linker |
| ISS 非结束 marker 的 illegal、unsupported 或 timeout | iss_sim | 核对 trap `tval`、扩展支持、priv、加载布局和 ISS 参数；只有 testlist 明确声明的 custom/trigger/context CSR 兼容性例外才可放宽 illegal 检查，且仍须执行 Spike |
| trace mismatch/`FAILED` | iss_cmp | 找 first mismatch，比较同一 ELF/seed 的两份规范化 trace |

## Output Contract

最终答复默认包含：

- `结论`：完成、失败归因或仍缺哪项外部证据。
- `复现`：可直接执行的最小命令和 seed。
- `证据`：首个失败文件/行或各阶段成功产物。
- `改动`：实际修改文件及行为影响；未编辑时明确说明。
- `边界`：明确 Spike 是否实际执行；哪些结论只覆盖 generator/GNU/Spike，哪些仍需 RTL/testbench。

不要把完整日志粘贴进答复；保留 2-5 条决定性证据和对应路径。
