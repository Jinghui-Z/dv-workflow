# riscv-dv Repository Layout

Use this map before editing. Paths are relative to the riscv-dv root.

## Execution Graph

```text
target/testlist + target/riscv_core_setting.sv
                  |
                  v
run.py --steps gen
  SystemVerilog -> simulator compile + UVM sim -> compile.log, sim log, seed.yaml, *.S
  pyflow       -> Python generator             -> sim log, seed.yaml, *.S
  riscv_csr_test -> gen_csr_test.py            -> *.S (no simulator log/seed.yaml)
                  |
                  v
run.py --steps gcc_compile
  RISCV_GCC         -> asm_test/*.o (linked RISC-V ELF executable)
  RISCV_OBJCOPY     -> asm_test/*.bin (addressless raw binary)
                  |
                  v
run.py --steps iss_sim --iss spike -> spike_sim/*.log
                  |
                  v
run.py --steps iss_cmp -> normalized CSV + iss_regr.log
```

`gen` is a generator dispatch stage, not a DUT RTL simulation. The generated `.o` suffix is historical; the file is a linked ELF, not a relocatable object.

For a positive-iteration selection that produces ELF files, the workflow acceptance boundary includes all three stages in one command: `--steps gen,gcc_compile,iss_sim --iss spike`. Compile-only, true generator-only, and `--skip-spike-check` single-stage runs are diagnostic exceptions, not equivalent acceptance paths.

## Ownership Map

| Path | Responsibility | Typical reason to edit |
|---|---|---|
| `run.py` | CLI, target defaults, stage dispatch, seeds, GCC/ISS commands | runner behavior or new predefined target |
| `scripts/lib.py` | YAML, subprocess and regression-list helpers | dependency/process/list parsing bug |
| `yaml/simulator.yaml` | simulator compile and run templates | add/fix simulator integration |
| `yaml/nanhu_directed.yaml`, `scripts/directed_catalog.py` | standalone NanHu cases and automatic candidate selection | register a native stream once |
| `yaml/big_random_feature_matrix.yaml` | NanHu random profiles | test compatible combinations |
| `src/riscv_checked*_instr_lib.sv`, `scripts/checked_stream_validation.py` | native self-checks and their Spike evidence | add a case, validate executed checks |
| `scripts/physical_layout.py` | randomized ELF and binary address validation | inspect per-program placement |
| `yaml/iss.yaml` | ISS command templates and required env vars | add/fix ISS integration |
| `target/<target>/riscv_core_setting.sv` | XLEN, ISA groups, privilege, MMU, CSR, interrupt, vector parameters | architecture profile |
| `target/<target>/testlist.yaml` | named tests, iterations, plusargs, GNU options, skip flags | regression intent |
| `src/riscv_instr_pkg.sv` | central enums and source includes | instruction/group/CSR/cause additions |
| `src/isa/*.sv` | instruction class constraints, assembly and encoding | ISA implementation |
| `src/riscv_instr_gen_config.sv` | generator knobs and post-randomize gating | feature enable/disable behavior |
| `src/riscv_asm_program_gen.sv` | program skeleton, init, trap handlers, signatures | privilege/platform-visible generation |
| `src/riscv_privileged_common_seq.sv` | privilege CSR setup and transitions | privileged extensions |
| `src/riscv_privil_reg.sv` | CSR field model | CSR/WARL modeling |
| `src/riscv_page_table*.sv` | PTEs, page tables, translation faults | MMU extensions |
| `src/riscv_vector_cfg.sv`, `src/riscv_load_store_instr_lib.sv` | vector state and memory constraints | Vector changes |
| `test/riscv_instr_test_lib.sv` | specialized UVM tests and assertions | encoding/group unit tests |
| `test/riscv_instr_base_test.sv` | generator test lifecycle and pass/fail report | common generator result semantics |
| `files.f`, package include lists | SystemVerilog compile closure | add a new source file |
| `scripts/link.ld` | ELF layout and entry | loader/boot address contract |
| `user_extension/` | local instruction extension hooks | portable custom extension |

## Testlist Fields

Current runner behavior is the contract. Common consumed fields:

| Field | Behavior |
|---|---|
| `test`, `iterations` | selection and count; zero entries are filtered before CLI override |
| `import` | recursively imports another testlist after replacing `<riscv_dv_root>` |
| exactly one of `gen_test`, `asm_test`, `c_test` | selects generated or directed input; special `riscv_csr_test` may omit all three |
| `gen_opts` | per-test generator runtime plusargs |
| `gcc_opts` | per-test GNU compile/link options |
| `iss_opts` | per-test ISS options |
| `iss_isa` | per-entry ISA override for the ISS |
| `min_checked_hits`, `check_primary_stream` | require completed native checks on Spike, optionally scoped to the sole primary stream |
| `min_process_switch_hits`, `min_hypertest_hits` | separate completion thresholds for process-switch and Hypertest injections |
| `no_gcc: 1` | skips GNU compile |
| `no_iss: 1` | makes `run.py` skip ISS simulation; the workflow blocks it for positive-iteration ELF acceptance |
| `allow_iss_illegal_instr: 1` | keeps strict Spike checking active but permits decoded CSR illegal traps only for addresses in the required `iss_allowed_illegal_csrs` list; preflight also requires the reason |
| `iss_allowed_illegal_csrs` | non-empty list of 12-bit CSR addresses allowed to trap for the scoped compatibility/invalid-privilege test; non-CSR illegal instructions still fail |

Fields such as `rtl_test`, per-entry `cmp_opts`, per-entry `sim_opts`, `no_post_compare` and `compare_opts` are not consumed by the current `run.py`. They may be downstream metadata, but they must not be cited as proof that the runner applied them.

## Stage Artifacts

| Stage | Required evidence |
|---|---|
| SystemVerilog generator compile | new `compile.log` and simulator executable, no compile/elaboration error |
| SystemVerilog generator simulation | one log per batch, matching seed key, `TEST PASSED`, no `TEST FAILED`, UVM warning/error/fatal counts all zero |
| pyflow generator | Python log reaches `TEST GENERATION DONE`, no traceback/nonzero command result, matching `.S` and seed key |
| `riscv_csr_test` script | expected non-empty `.S`; no UVM sim log or `seed.yaml` is produced |
| GNU compile | non-empty `.o` ELF and `.bin` per expected generated test |
| Spike simulation | non-empty `spike_sim/*.log` per ELF from the same run |
| ISS comparison | both source logs, normalized traces, explicit PASSED/FAILED report |

For `iterations=N`, `.S/.o/.bin` normally use index `0..N-1`. Generator simulation logs and `seed.yaml` are per batch; with `batch_size=0` there is one batch, otherwise expect `ceil(N/batch_size)`.
