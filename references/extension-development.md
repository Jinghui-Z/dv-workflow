# Extension Development

Use this reference for changes to targets, testlists, instructions, CSRs, privilege/MMU behavior, Vector support or runner integration.

## Change Strategy

1. Write the architectural requirement and DUT profile boundary before editing.
2. Find 2-5 analogous implementations in the current fork, including RV32/RV64 and enabled/disabled cases.
3. Identify every layer in the matrices below; mark non-applicable layers with a reason.
4. Add a narrow fixed-seed or assertion-based test that fails before the change when feasible.
5. Validate generator legality, GNU acceptance and semantic hit separately.
6. Run at least one neighboring legacy target when shared code changes.

## New Target

Required checks:

- `target/<name>/riscv_core_setting.sv`: XLEN, `supported_isa`, unsupported instructions, privilege, SATP, PMP/ePMP, debug, interrupts/exceptions, CSR list, harts and Vector parameters.
- `target/<name>/testlist.yaml`: named smoke tests with explicit `gen_opts`, matching `gcc_opts`, iterations and skip flags.
- `run.py`: register predefined defaults, or use `--custom_target` with explicit `--isa/--mabi` for later stages.
- simulator backend: a SystemVerilog target is not automatically implemented by pyflow.
- documentation: state platform placeholders and what the target does not model.

Do not infer numeric platform parameters from an extension checklist. VLEN/ELEN, harts, interrupt count, memory map, reset PC and PMA regions require project evidence.

## New Instruction or ISA Group

Check the full registration chain:

| Layer | Questions |
|---|---|
| enums | Are instruction name, group, category and format represented? |
| class | Are operands, XLEN, immediates, register groups, masks and reserved encodings constrained? |
| registration/include | Is the class registered and its source included before use? |
| assembly | Is the canonical mnemonic/operand order accepted by the intended GNU version? |
| encoding | Does `convert2bin()` or a GNU golden check cover all forms? |
| group gating | Does target `supported_isa` and optional `+march` select exactly the legal classes? |
| config | Does the `+enable_*` plusarg participate in post-randomize filtering? |
| negative behavior | Are disabled groups excluded from normal and illegal-instruction generation as intended? |
| coverage | Is the new group/form sampled, or is a documented external check required? |
| testlist | Do `gen_opts` and `gcc_opts -march/-mabi` match the target? |

For aggregate extensions, model subset relationships explicitly. Do not silently enable a superset instruction (for example a related bitmanip instruction) when the target advertises only a strict subset.

## CSR and Privileged Extensions

Check:

- CSR enum/address and privilege/read-only classification;
- target implemented CSR whitelist;
- register field model, reset value, WARL/WPRI/read-only behavior;
- initialization order before lowering privilege;
- delegation, state-enable and trap handler interaction;
- invalid-level/random CSR filters;
- RV32 high halves where required;
- observable signature/checker path.

Generating a CSR write is not a semantic checker. Counter overflow, timer delivery, interrupt injection, WARL readback and external debug transport usually need ISS or RTL/testbench evidence.

## MMU, Memory and Platform Features

For SATP/PTE changes, validate each supported mode independently and inspect valid leaf, non-leaf and invalid PTE encodings. Separate architectural permission/fault generation from PMA/PBMT/MMIO responder behavior.

Never hard-code a platform address as universally valid. A platform test must identify:

- reset/entry/load address and writable RAM;
- signature region;
- ACLINT/PLIC base, context, stride and access width;
- who configures priority/enable/threshold;
- who injects the interrupt or services MMIO;
- expected timeout/no-response behavior.

## Vector Changes

Validate across representative SEW and integer/fractional LMUL combinations. Distinguish data EMUL from indexed operand EMUL and check register-group alignment/bounds, mask rules, widening/narrowing overlap, whole-register/mask memory fixed EEW, segment NFIELDS and immediate signedness.

Generator compilation is insufficient. Require GNU assembly/objdump evidence for every new syntax/form where no reliable `convert2bin()` exists.

## Testlist Contract

- Exactly one of `gen_test`, `asm_test`, `c_test` per runnable entry, except the runner's special `riscv_csr_test`, which may omit all three and calls `gen_csr_test.py`.
- `iterations` is a non-negative integer; zero means disabled before CLI override.
- `gen_opts` is runtime generator configuration.
- global `--cmp_opts` is generator compile configuration; per-entry `cmp_opts` is ignored by current runner.
- global `--sim_opts` and per-entry `gen_opts` are not interchangeable.
- `gcc_opts` controls GNU only.
- `no_gcc` is reserved for a true generator-only flow. A positive-iteration test that produces ELF must not use `no_iss`; normal acceptance requires `--steps gen,gcc_compile,iss_sim --iss spike`.
- `allow_iss_illegal_instr: 1` is a scoped CSR allowlist, not a skip: use it only for an expected privilege trap or a missing custom/trigger/context CSR model, pair it with non-empty `iss_allowed_illegal_csrs`, document the CSR and expected trap, and still run the full generator/GNU/Spike flow. The runner must continue rejecting non-CSR illegal instructions and unlisted CSR addresses.
- `rtl_test` is downstream metadata unless another integration consumes it.

## Validation Matrix

Scale validation with change scope:

| Change | Minimum evidence |
|---|---|
| testlist-only | preflight, fixed-seed generator/GNU/Spike run for ELF tests, expected artifacts, feature hit grep/objdump |
| target-only | complete generator/GNU/Spike base smoke + each changed mode + neighboring target compile |
| instruction class/group | complete generator/GNU/Spike run, positive/negative group test, GNU golden/objdump, RV32/RV64 gates as applicable |
| constraint/config | original failing seed, complete Spike confirmation, additional seeds, disabled-feature negative run |
| CSR/privilege/MMU | fixed-seed generator/GNU/Spike run, emitted setup/trap evidence, relevant mode variants |
| shared runner/script | focused unit behavior plus at least two existing targets/stages |

Report generator, GNU, Spike, optional other ISS and RTL results as separate claims.
