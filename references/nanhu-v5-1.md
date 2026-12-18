# NanHu V5.1 Profile

This reference describes the current `target/nanhu_v5_1` integration in the audited fork. Re-read target source and testlist after any revision change.

## Defaults

| Setting | Current value | Status |
|---|---|---|
| backend | SystemVerilog/UVM only | pyflow is rejected by `run.py` |
| XLEN / ABI | RV64 / `lp64d` | predefined target default |
| privilege | M/S/U; runner `priv=msu` | generation boot mode remains per-test `+boot_mode=` |
| translation | Sv39 default | Sv48/Bare selected at generator compile time |
| Vector | VLEN=128, ELEN=64, MAX_LMUL=8 | integration assumptions, not confirmed by the workbook |
| harts | 1 | multi-hart integration requires a separate confirmed target |
| link/load | `_start` at `0x80000000` | raw `.bin` has no address; RTL loader/reset PC must agree |
| normal acceptance ISS | Spike | required after generator and GNU stages for every ELF-producing test |
| ISS timeout | 120 seconds minimum | pass explicitly to preflight and `run.py` |

Use separate output directories and compile caches for modes:

```bash
# Sv39: no mode define
--cmp_opts ''

# Sv48
--cmp_opts '+define+NANHU_V5_1_SV48'

# Bare
--cmp_opts '+define+NANHU_V5_1_BARE'
```

The Sv48 and Bare defines are mutually exclusive. Bare does not validate Svinval, Svpbmt or Svade behavior.

## Native self-checks and physical placement

Read [native-directed.md](native-directed.md) when adding a directed case or running the random mix. The standalone testlist is `yaml/nanhu_directed.yaml`. Enabled entries supply automatic candidates in `yaml/big_random_feature_matrix.yaml` under `nanhu_big_random_checked`. Explicit stream lists select a closed set. Check the per-program SV eligibility log and Spike completion reports.

With `+enable_random_phys_layout=1`, the dispatcher stays at `0x80000000`. The main text and writable data move independently of the boot address. Keep the raw loader address fixed and hand off `asm_test/*.phys-layout.json` with each binary. Use the standard linker, one hart, Sv39 or Sv48, data pages and MPRV=0. Leave it off for bare programs, PMP or page-table exception injection. Physical randomization supports M/S/U and random boot. S/U programs map low virtual addresses to `0x80000000 + VA` within the first 4 MiB. The checked streams themselves still require M-mode.

## Recommended Command

```bash
python3 "$DV_WORKFLOW_SKILL_HOME/scripts/dv_preflight.py" \
  --repo "$RISCV_DV_HOME" --target nanhu_v5_1 \
  --test <nanhu-test> --simulator vcs \
  --steps gen,gcc_compile,iss_sim --iss spike \
  --iss-timeout 120 \
  --seed <fixed-seed> --output <fresh-output>

python3 run.py \
  --target nanhu_v5_1 \
  --test <nanhu-test> \
  --simulator vcs \
  --steps gen,gcc_compile,iss_sim \
  --iss spike \
  --iss_timeout 120 \
  --seed <fixed-seed> \
  --output <fresh-output>
```

This runs the UVM instruction generator, GNU toolchain and Spike. It does not run NanHu RTL. `rtl_test: core_base_test` is metadata not consumed by `run.py`.

## Testlist Shape

The target smoke list `target/nanhu_v5_1/testlist.yaml` has 16 entries: 14 enabled smoke tests, plus two entries at `iterations: 0`.

- Enabled families: base, scalar extensions, scalar crypto, strict Zbkc, Svinval/Svpbmt, Svade, STVAL delegation, CSR/invalid CSR, Sscofpmf, stateen, Vector/Zvbb, S-mode Vector and Debug ROM.
- `nanhu_v5_1_scalar_encoding_unit`: generator assertion test only; its `riscv_scalar_ext_encoding_test` generator is recognized as generator-only and does not produce `.S/.o/.bin`, so use `--steps gen` in both preflight and `run.py`.
- `nanhu_v5_1_platform_interrupt_example`: integration template with placeholder platform addresses.

To run a disabled entry, copy the testlist, change only that entry to a positive iteration count, and pass `--testlist <copy>`. `--iterations 1` cannot revive it.

All currently enabled ELF-producing entries are expected to execute Spike. A future positive-iteration entry marked `no_iss: 1` is blocked by preflight; removing the flag is valid only after its generated ISA and Spike options are made compatible. The only current scoped illegal-trap entries are `nanhu_v5_1_csr_smoke` and `nanhu_v5_1_invalid_csr_smode_smoke`: both intentionally access NanHu trigger/context CSR addresses, set `allow_iss_illegal_instr: 1`, enumerate the exact addresses in `iss_allowed_illegal_csrs`, and explain the reason in `description`/`iss_illegal_reason`. Preflight reports `SPIKE_ILLEGAL_CSR_ALLOWLIST`; runner strict checking remains active and rejects every non-CSR illegal or unlisted CSR. They still run `--steps gen,gcc_compile,iss_sim --iss spike` and require a non-empty log. `--skip-spike-check` may isolate generator/GNU failures, but that diagnostic run is never a NanHu acceptance result. Do not use `--steps all` for the normal flow because it adds the separate two-ISS compare stage.

The generator terminates through the fixed custom word `0x0005006b`. Strict NanHu Spike checking permits no illegal trap, or exactly one marker trap whose following `tval` is `0x0005006b`. The two scoped CSR entries may additionally trap only on CSR instructions whose decoded address is listed in `iss_allowed_illegal_csrs`; unrelated instructions, unlisted CSRs, missing context, repeated markers or a timeout remain failures. Do not apply the exception to ordinary tests or to an entry merely suspected of using an unsupported ISA extension.

## Integration Guards

### Signature and MMIO

The STVAL/Svade/Svpbmt tests use scratch signature addresses near `0x8ffffff0`. These are generator observation channels, not confirmed NanHu writable addresses. Before RTL use, replace them with a real writable region and connect the testbench checker.

The disabled platform interrupt template uses traditional ACLINT/PLIC addresses and strides. Before enabling it, confirm the SoC map and ensure the testbench or firmware configures priority, enable and threshold and actually injects the interrupt. Claim/complete generation alone is not end-to-end interrupt verification.

### Vector

Confirm VLEN/ELEN/MAX_LMUL against the RTL before using the target for coverage. Current Vector smoke disables segment generation because the source workbook records a NanHu LSQ risk. Passing the smoke cannot be reported as segment coverage or complete Vector 1.0 compliance.

### Architecture Boundaries

riscv-dv primarily creates legal/targeted stimulus. These still require external semantic checking:

- PBMT memory type, PMA/cacheability/coherence and Za64rs reservation shape;
- timer/counter overflow delivery and interrupt routing;
- Debug transport, halt/resume, single-step result and trigger action;
- etrace, RAS/RERI, Zkt timing and forward progress;
- DUT execution results and complete privileged/Vector compliance.

## Handoff to RTL

Provide all of the following:

```text
git revision and dirty diff identity
full run.py command and generator seed.yaml
ELF plus raw binary and, if enabled, *.phys-layout.json
Native check completion reports, including skipped injections
ELF entry/_start and binary load address (default 0x80000000)
target mode (Sv39/Sv48/Bare), VLEN/ELEN and hart count
signature/MMIO addresses and responder ownership
required/forbidden feature evidence from assembly/objdump
generator, GNU and Spike logs, stated separately from RTL result
```
