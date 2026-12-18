# Generation Workflow

All commands run from `$RISCV_DV_HOME`. Use a fresh output directory for every configuration and experiment.

## 1. Environment

```bash
cd "$RISCV_DV_HOME"
python3 -m pip install -r requirements.txt
python3 -c 'import sys,yaml; print(sys.executable); print(yaml.__file__); assert callable(yaml.safe_load)'

export RISCV_GCC=/path/to/riscv64-unknown-elf-gcc
export RISCV_OBJCOPY=/path/to/riscv64-unknown-elf-objcopy
export SPIKE_PATH=/path/to/riscv-isa-sim/bin
"$RISCV_GCC" --version
"$RISCV_OBJCOPY" --version
"$SPIKE_PATH/spike" --help
```

The GNU triplet may differ. The selected toolchain must accept the test's final `-march` and `-mabi`. For SystemVerilog generation, verify the selected command from `yaml/simulator.yaml` is on `PATH` and its license is usable.

ISS environment variables are defined by `yaml/iss.yaml`, commonly `SPIKE_PATH`, `OVPSIM_PATH`, `SAIL_RISCV`, `WHISPER_ISS`, and `RENODE_PATH`. `SPIKE_PATH` is the directory containing the executable. Some development Spike builds do not implement `--version`, so use `spike --help` for the identity banner. Preflight also probes `--isa=rv64i_zicclsm`; reaching the expected ELF mapping error proves ISA parsing, while `unsupported extension` is blocking.

## 2. Preflight

Pass the same selection, stages, seed and supported compile/ISA values that will be used by `run.py`:

```bash
python3 "$DV_WORKFLOW_SKILL_HOME/scripts/dv_preflight.py" \
  --repo "$RISCV_DV_HOME" \
  --target rv64gc \
  --test riscv_arithmetic_basic_test \
  --steps gen,gcc_compile,iss_sim \
  --iss spike \
  --iss-timeout 10 \
  --simulator vcs \
  --seed 12001 \
  --output out/repro_12001
```

Exit code `0` means no blocking error; warnings still require review. Add `--json` for machine-readable output.
Pass the same `--testlist` and global `--sim_opts` to both commands. The NanHu checks inspect relevant plusargs in `sim_opts` and `gen_opts`. Keep `gcc_opts/iss_opts` and other unmodeled options in the reproduction record and preserve them in the actual run.

### Scoped CSR illegal traps

An ELF-producing test must still run Spike when it intentionally expects an illegal trap
for a custom, trigger, or context CSR, whether because of privilege checking or a missing
Spike CSR model. Declare that narrow scope in
the testlist with `allow_iss_illegal_instr: 1` and a non-empty
`iss_allowed_illegal_csrs` list. Make the entry `description` identify the CSR
name/address, why the trap is expected, and the intended scope. The runner keeps strict
checking active: it decodes each illegal trap's `tval` as a CSR instruction and accepts
only an address in that list. Non-CSR illegal instructions, unlisted CSR addresses,
missing `tval`, repeated test-done markers, timeouts and access faults still fail.

For such an entry, keep the normal command shape and record the compatibility evidence:

```yaml
- test: <csr-compatibility-test>
  description: >
    Intentionally accesses custom/trigger/context CSR <name/address>; the selected
    Spike build does not model it and an illegal-instruction trap is expected.
  allow_iss_illegal_instr: 1
  iss_allowed_illegal_csrs:
    - <12-bit-csr-address>
  iss_illegal_reason: <why this exact CSR trap is expected>
```

```bash
python3 run.py --target <target> --test <csr-compatibility-test> \
  --steps gen,gcc_compile,iss_sim --iss spike --iss_timeout <seconds> \
  --seed <seed> --output <fresh-output>
```

The resulting log must be non-empty. Correlate each permitted illegal trap with the
declared CSR instruction (using the ELF disassembly and the trap PC/tval); unrelated
illegal instructions, missing trap context, timeout, access fault or platform failure
remain failures. Report whether the accepted trap is an architectural privilege result or
a Spike model limitation; neither is proof of DUT architectural correctness.

The preflight result is expected to be `READY_WITH_WARNINGS` with
`SPIKE_ILLEGAL_CSR_ALLOWLIST` for this narrow case. A flag without a valid non-empty
allowlist and the required description/scope is a preflight error; a clean `READY` result
must not be interpreted as evidence that the unsupported CSR was modeled.

## 3. Minimal Run

```bash
python3 run.py \
  --target <target> \
  --test <test> \
  --simulator <simulator> \
  --steps gen,gcc_compile,iss_sim \
  --iss spike \
  --iss_timeout <seconds> \
  --seed <seed> \
  --output <fresh-output>
```

Use exact comma-separated stage names from `gen,gcc_compile,iss_sim,iss_cmp`. The runner uses loose regex matching and may exit successfully for a misspelled stage, so the skill treats unknown tokens as errors.

For multiple iterations use `--start_seed`, not fixed `--seed`:

```bash
python3 run.py --target <target> --test <test> \
  --iterations 20 --batch_size 5 --start_seed 12000 \
  --steps gen,gcc_compile,iss_sim --iss spike \
  --output <fresh-output>
```

Test names are exact and comma-separated without spaces. `--iterations N` only overrides entries whose testlist count is already greater than zero. Pass the same positive timeout to preflight (`--iss-timeout` or `--iss_timeout`) and `run.py` (`--iss_timeout`); NanHu requires at least 120 seconds.

## 4. Diagnostic-Only Stages

Normal ELF-producing acceptance must stay on `gen,gcc_compile,iss_sim` with Spike. Use a partial stage only to establish the first failure, and make the bypass explicit in preflight:

```bash
python3 "$DV_WORKFLOW_SKILL_HOME/scripts/dv_preflight.py" \
  --repo "$RISCV_DV_HOME" --target <target> --test <test> \
  --steps gen --seed <seed> \
  --skip-spike-check --output <diagnostic-output>
python3 run.py <selection> --steps gen --seed <seed> --output <gen-output>
```

The preflight warning is part of the diagnostic record and means the result is not final acceptance. The same switch can authorize a `gcc_compile`-only or `iss_sim`-only diagnosis; those stages require matching artifacts already present in the output directory. Do not use artifacts from another revision or generator configuration. After the cause is fixed, rerun the complete normal command.

To inspect expanded commands without executing them:

```bash
python3 run.py <full-selection> --debug <command-log> --output <fresh-output>
```

`--debug` is a dry-run command emitter, not verbose logging. It still creates the output skeleton and debug file. Use `--verbose` for detailed executed-command logging.

## 5. Compile Cache

For repeated tests with an identical generator build:

```bash
python3 run.py --target <target> --simulator <simulator> \
  --steps gen --co --cmp_opts '<compile-options>' --output <cache-output>

python3 run.py --target <target> --test <test> --simulator <simulator> \
  --steps gen,gcc_compile,iss_sim --iss spike --so \
  --cmp_opts '<same-options>' --seed <seed> \
  --output <cache-output>
```

`--co` means SystemVerilog generator compile-only; it is unrelated to GNU `gcc_compile`. `--co` and `--so` are mutually exclusive, and `--co` has no useful pyflow action.

Cache identity includes at least source revision and dirty diff, target/core settings, simulator, `--cmp_opts`, coverage, experimental mode, and user extension. `--so` does not verify this identity; any change requires a new cache.

## 6. Seed Replay

The generator writes actual batch seeds to `<output>/seed.yaml`.

```bash
python3 run.py --target <same-target> --test <same-tests> \
  --iterations <same-count> --batch_size <same-batch-size> \
  --steps gen,gcc_compile,iss_sim --iss spike \
  --seed_yaml <old-output>/seed.yaml \
  --output <fresh-replay-output>
```

Keep target, testlist, simulator, source revision, `cmp_opts`, `sim_opts`, `gen_opts`, iterations and batch size unchanged. Seed keys identify test batches, not individual assembly indices. A missing key can silently fall back to another seed source or randomness, so compare selected batch IDs against the YAML before accepting a replay.

## 7. Success Criteria

Do not use the process return code or an old file as the sole criterion.

1. All relevant artifacts are newly created and non-empty.
2. Every new SystemVerilog generator log contains `TEST PASSED`, contains no `TEST FAILED`, and reports `UVM_WARNING : 0`, `UVM_ERROR : 0`, `UVM_FATAL : 0`.
3. Every pyflow job reaches `TEST GENERATION DONE`, has no traceback/nonzero wrapper result, and produces the expected `.S`; do not require a UVM summary.
4. `riscv_csr_test` is generated by `gen_csr_test.py`; validate its `.S` files directly and do not require a simulator log or `seed.yaml`.
5. Expected `.S` count equals effective iterations for every assembly-producing flow, except generator-only unit tests.
6. Expected `.o/.bin` counts equal effective iterations, except `no_gcc` or generator-only tests.
7. `readelf -h <file>.o` identifies a RISC-V executable; inspect entry and symbols when handing off to RTL.
8. Every ELF-producing positive-iteration test has a non-empty Spike log from that exact ELF; `no_iss: 1` is a blocking configuration error for normal acceptance. For strict NanHu tests, a log may have no illegal trap; if one occurs, the only permitted default trap is a single generated test-done marker whose following `tval` is `0x0005006b`. A scoped CSR entry must use `allow_iss_illegal_instr: 1` plus `iss_allowed_illegal_csrs`; every additional illegal must decode from `tval` to a listed CSR instruction. A non-CSR illegal, unlisted CSR, missing `tval` or repeated marker fails acceptance.
9. New architecture tests have case-specific evidence: required instructions/CSR setup appear and forbidden instructions do not.
10. Spike success is reported separately from generator/GNU success, and neither is reported as DUT semantic success.
