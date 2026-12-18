# NanHu 原生定向流与大随机

在 DV 仓库根目录操作。先读当前的 `yaml/nanhu_directed.yaml`、`scripts/directed_catalog.py`、`src/riscv_checked_instr_lib.sv`、`src/riscv_asm_program_gen.sv` 和 `yaml/big_random_feature_matrix.yaml`。保留旧用例并沿用已有目录与开关。

## 新增一个场景

1. 从 Hypertest 或规格中提取必须成立的初始状态、指令依赖、期望值和异常条件。记录原始 case 名称，说明保留的断言以及没有移植的前提。为操作数、布局、依赖距离等安全自由度引入 seed 随机化。单独列出需要 FCOV 或 testbench 才能证实的内部事件。
2. 优先在已有库中增加 `riscv_checked_<topic>_stream extends riscv_checked_stream`。注册 UVM 工厂类，并实现 `emit_body()`。新文件在 `src/riscv_instr_pkg.sv` 中按依赖顺序 include。检查 `supports_config()` 和 `automatic_candidate()`，保证显式错误配置能报错，随机入口仅选择兼容项。带预期异常的场景需要自己的 handler、恢复及 Spike 证据，通用 checked 验证器会拒绝块内 trap。
3. 复用基类的唯一标签、GPR 保存恢复和 `# DV_CHECKED:` 注释。保留 x31 做栈帧基址，`check_gpr()` 使用 x30。用独立计算的期望值检查结果，失败跳到 `sym("fail")`。所有退出路径有界。还原本流修改的 CSR、FP、Vector、页表和 handler 状态。使用私有 `sym("data")` 或审核过的写入范围，验证宽度、索引、别名与 guard。确认安全后才在 `check_restricted_directed_stream` 登记精确类名。不能用宽泛通配符放行任意写入。
4. 在 **`yaml/nanhu_directed.yaml`** 追加独立条目，使用相邻用例的 `gcc_opts` 和所需扩展开关。每个启用条目只有一个主流。下方模板可追加至现有 YAML，替换名称、描述与注入密度。不要新建同名 YAML、单独维护池或给每个场景增加新开关。

```yaml
- test: nanhu_directed_<topic>
  description: <说明目标行为和自检结果>
  iterations: 1
  gen_test: riscv_instr_base_test
  min_checked_hits: 2
  check_primary_stream: true
  gen_opts: >-
    +instr_cnt=1000 +num_of_sub_program=0 +boot_mode=m
    +no_branch_jump=1 +no_csr_instr=1 +no_ebreak=1 +no_ecall=1 +no_dret=1 +no_wfi=1
    +restrict_store_to_data=1 +enable_random_phys_layout=1 +enable_floating_point=1
    +directed_instr_0=riscv_checked_<topic>_stream,2
  gcc_opts: *nanhu_gcc
```

5. 定向模式中的 N 为每千条基础指令的注入密度。关闭外围随机分支可避免跳过检查。已有进程切换使用 `riscv_process_switch_stream` 和独立的 `min_process_switch_hits`，不设置 `check_primary_stream`。向量流需启用 `+enable_vector_extension=1 +use_vector_1_0=1` 并核对 VLEN。
6. 在 DV 仓库执行 `python3 -m unittest scripts.tests.test_directed_catalog scripts.tests.test_checked_stream_validation scripts.tests.test_physical_layout`，核对工厂注册、清单、严格 store 审核、Spike 标记与地址布局。随后运行独立验收和混跑验收。补充负例，检查错误期望值、缺少标记、无实际命中或不兼容配置会被拒绝。新增共享逻辑时回归相邻目标。若新增条件导致默认混跑不适用，提供兼容的大随机入口，同样使用自动池并证明该类确实执行。

## 自动池的行为

`run.py` 在 NanHu 上启用 `+enable_random_directed_instr=1` 且没有显式 `+directed_instr_N` 或 `+stream_name_N` 时，从上述清单读取启用项，按类名去重后加入原有普通候选。重复登记同一个类的参数变体不会增加抽样权重。自动池读取的是类名，独立用例的 `gen_opts` 不会传入混跑。混跑模板必须自行启用必要的 ISA 和运行前提。显式列表在随机模式中作为封闭权重集合，`+random_directed_instr_ratio` 控制总密度。不要手工传入内部 `+nanhu_directed_pool`。

通用原生检查要求单 hart、实际 M-mode、MPRV=0、数据页和访存可用，关闭 IRQ/NMI 与 PMP 异常注入。随机 boot 只有在实际抽到兼容模式时才能选中相应类。进程切换要求固定 M 和 Sv39/Sv48。保留 kernel/debug 与特殊模式过滤。随机 Hypertest 的 C/ASM 适配池仍由 `+enable_random_hypertest` 和相应候选文件控制。

## 生成与证据

以下脚本在内部用相同选择和参数依次执行 preflight 与 `run.py`，包括 `--steps gen,gcc_compile,iss_sim --iss spike`。脚本默认 Sv48，显式设置 `CMP_OPTS=''` 可选 Sv39。使用独立输出目录。禁用外部中断注入。

```bash
cd "$RISCV_DV_HOME"
TESTLIST=yaml/nanhu_directed.yaml TEST=nanhu_directed_forwarding ITERATIONS=1 START_SEED=20261217 ./dv_big_random.sh
TESTLIST=yaml/nanhu_directed.yaml TEST=all ITERATIONS=1 START_SEED=20261217 ./dv_big_random.sh
TEST=nanhu_big_random_checked ITERATIONS=3 START_SEED=20261218 ./dv_big_random.sh
```

- 单独验收将第一行用例名替换为新增条目。preflight 报告 `NANHU_CATALOG` 表示清单解析成功，实际筛选看仿真日志中的 `Random directed instruction candidates` 和 `Selected random directed instruction stream`。保存生成器编译与运行日志、seed.yaml、命令及工具版本。要求 UVM warning/error/fatal 全零。
- 检查 `asm_test/*.S`、ELF、BIN、`spike_sim/*.log`。在 `spike_sim/*.checked-validation.json` 查看 `program_pass`、`required_stream`、`minimum_hits`、`stream_hits`、`injection_hits`、`skipped_injections`。进程切换另查 `*.process-switch-validation.json`。正向通过要求相应流的完成次数达到阈值。混跑的总阈值不能证明新增类已执行，必须单看该类。若被分支跳过，换 seed 或补充兼容混跑，记录跳过数。RTL 仍要检查实际提交、退出及微架构覆盖。
- 开启 `+enable_random_phys_layout=1` 时检查 `asm_test/*.phys-layout.json`。固定 `_start=0x80000000`，随机化 `h0_start` 所在页和代码之后的数据页间隔，每项独立选择 1 至 64 个 4 KiB 页。物理布局支持单 hart 的 M/S/U 或随机 boot，需 Sv39/Sv48、数据页、MPRV=0，并禁用 PMP、bare_program 和 `+enable_page_table_exception`。保持固定 M 映像的 `_end <= 0x88000000`。S/U 沿用低位 VA 映射到 `0x80000000 + VA`，映像须满足 `_end <= 0x80400000`。用相同 seed 回放比对布局，再用不同 seed 比较代码和数据地址。该选项不替代 store 范围限制。不能将随机的代码地址当成 BIN 加载地址。
