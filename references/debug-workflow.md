# Debug Workflow

Debug the earliest failed stage. Later missing files are usually consequences, not independent root causes.

## Fast Triage

```bash
python3 "$DV_WORKFLOW_SKILL_HOME/scripts/dv_log_triage.py" <log-or-output-dir>
python3 "$DV_WORKFLOW_SKILL_HOME/scripts/dv_log_triage.py" --json <path>...
```

The classifier reports decisive lines and a stage-specific checklist. It does not prove root cause; confirm findings against the expanded command and source.

For an ELF-producing test, the baseline and final confirmation use `--steps gen,gcc_compile,iss_sim --iss spike`. A partial-stage reproduction must first pass preflight with `--skip-spike-check`; retain its warning as evidence that the run is diagnostic-only, then return to the complete Spike flow after the fix.

## 1. Dependency and Configuration

Typical evidence:

- `module 'yaml' has no attribute 'safe_load'` or missing `YAMLError`
- `ModuleNotFoundError`, missing environment variable or `command not found`
- simulator license checkout failure
- target/test/testlist not found

For YAML, inspect the exact interpreter used by `run.py`:

```bash
python3 -c 'import sys,yaml; print(sys.executable); print(yaml.__file__); print(getattr(yaml,"__path__",None)); assert callable(getattr(yaml,"safe_load",None))'
python3 -m pip install -r requirements.txt
```

An origin of `None` with a path pointing at the repository's `yaml/` directory means the configuration directory was imported as a namespace because PyYAML is unavailable. Install with the same `python3 -m pip`; do not rename configuration files as a workaround.

If test selection fails, check exact comma-separated names, imported testlists and effective `iterations`. An entry at zero cannot be enabled from the CLI.

## 2. Generator Compile or Elaboration

Primary evidence is the first actual error in `compile.log`, not the final `make` failure. Record the expanded compile command and inspect:

- first `Error-[...]`, syntax/type/package/include failure and file:line;
- whether a new `.sv` file is included through the correct package/file list;
- target include directory and user extension path;
- stale simulator executable from another target or `cmp_opts` mode;
- simulator/UVM version and license.

Ordinary compiler warnings do not by themselves mean failure. Re-run compile-only into a new directory:

```bash
python3 run.py --target <target> --simulator <simulator> \
  --steps gen --co --cmp_opts '<opts>' --output <fresh-compile-output>
```

## 3. UVM Constraint or Randomization

Typical evidence is `CNST-CIF`, `Constraints inconsistency failure`, `randomize() failed`, or `Randomization failed!` in `sim_<test>_<batch>.log`.

1. Replay the exact batch seed with the same build and options.
2. Reduce to one test, one iteration and a smaller `+instr_cnt` only if the same conflict remains.
3. Read the conflict set printed by the simulator; identify which constraints are simultaneously active.
4. Check target `supported_isa`, `+march`, feature enable plusargs, XLEN, privilege mode, vector SEW/LMUL/EMUL and reserved-register constraints.
5. Disable one suspected constraint only as an experiment. The final fix must preserve architectural legality rather than weakening unrelated constraints.

If randomization passes but no `.S` appears, inspect the first UVM warning/error/fatal, output path, assembly write step and batch indices.

## 4. Generator Runtime Result

For the SystemVerilog backend, `test/riscv_instr_base_test.sv` treats warnings as a failed generator result. Require all three UVM summary counts to be zero and reject any `TEST FAILED`, even when the process exits zero. Batch/LSF execution may not propagate all child failures reliably.

For pyflow, require `TEST GENERATION DONE`, no Python traceback/nonzero wrapper result and the expected new `.S`; there is no UVM summary. The special `riscv_csr_test` runs `gen_csr_test.py` and has neither a simulator log nor `seed.yaml`, so debug its Python command and generated `.S` directly.

Use the generated `.S` as semantic evidence only after checking it is new and non-empty. For a new feature, inspect required and forbidden mnemonics or CSR setup; randomization success can still mean zero useful hits.

## 5. GNU Compile, Link or Objcopy

Typical signatures:

- `unrecognized opcode` or extension required
- illegal operands or bad register class
- relocation truncated/overflow, undefined reference, section overlap
- objcopy cannot recognize the ELF

Recover the exact command with `--debug`. Compare three independent layers:

```text
target supported_isa / optional +march enum list
          vs
test gen_opts feature enables
          vs
GNU gcc_opts -march/-mabi
```

Inspect the first rejected assembly line. Do not solve a generator bug by broadening `-march` beyond the DUT profile. After success, use `readelf -h`, `readelf -s` and the matching `objdump -d` to verify architecture, executable type, entry and encoding.

## 6. ISS Simulation

Confirm that the test is not `no_iss`, the `.o` ELF exists, and preflight reports `SPIKE_ZICCLSM_OK` for the exact `$SPIKE_PATH/spike`. Then check the exact Spike ISA and privilege options, loader address, entry, timeout, illegal/unsupported instruction and platform-dependent MMIO. NanHu uses `--iss_timeout 120` or greater; a shorter timeout is a configuration failure, not evidence of an architectural hang.

NanHu's generated `test_done` sequence contains `.word 0x0005006b`. A strict successful log may have no illegal trap; if one occurs, the default permitted trap is one marker whose immediately following `tval` is `0x0005006b`. A scoped custom/trigger/context CSR test must set `allow_iss_illegal_instr: 1`, provide the exact 12-bit addresses in `iss_allowed_illegal_csrs`, document the reason, and still execute the full `--steps gen,gcc_compile,iss_sim --iss spike` flow. Runner decodes each additional illegal `tval` and rejects non-CSR instructions or unlisted CSR addresses; missing `tval`, repeated markers, unsupported extensions, timeouts and platform faults are not covered.

A Spike limitation is not proof of an illegal DUT feature, but it remains a blocking acceptance gap. Do not turn `no_iss` or `--skip-spike-check` into a passing result; fix the stimulus/options/tool compatibility or report the run as incomplete.

## 7. ISS Comparison

Compare exactly two ISS runs of the same ELF. Find the first architectural mismatch in normalized CSV and inspect both raw logs around that instruction.

Current runner hazards to check before blaming either ISS:

- `iss_cmp` does not skip `no_iss` tests.
- In the audited source, `iss_sim` writes `<test>_<index>.log` while `iss_cmp` looks for `<test>.<index>.log`. A missing `_sim/*.log` in a compare/converter stack is therefore a compare input/naming defect, not an ISS execution failure.
- Parser differences, missing commit records and unsupported CSRs can create trace-alignment failures before the true architectural difference.

## Evidence Record

For each debug loop retain:

```text
repo revision + dirty state:
full command:
target/testlist/test:
steps/simulator/ISS:
ISS timeout:
skip-spike-check reason (diagnostics only):
cmp_opts/sim_opts/gcc_opts:
iterations/batch_size/seed source:
first failing stage:
first decisive log line:
expected vs actual artifacts:
single variable changed:
result with same seed:
```
