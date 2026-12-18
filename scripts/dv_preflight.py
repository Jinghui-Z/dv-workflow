#!/usr/bin/env python3
"""Validate a riscv-dv run before invoking the expensive flow."""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any


VALID_STEPS = ("gen", "gcc_compile", "iss_sim", "iss_cmp")
REQUIRED_SPIKE_STAGES = frozenset(("gen", "gcc_compile", "iss_sim"))
SPIKE_PROBE_ISA = "rv64i_zicclsm"
NANHU_MIN_ISS_TIMEOUT = 120
COMPARE_ISS = {"spike", "ovpsim", "sail", "whisper"}
SIMULATOR_TOOLS = {
    "vcs": ("vcs",),
    "ius": ("irun",),
    "questa": ("vlog", "vopt", "vsim"),
    "dsim": ("dsim",),
    "qrun": ("qrun",),
    "riviera": ("vlog", "vsim"),
    "xlm": ("xrun",),
    "pyflow": (),
}
ISS_TOOLS = {
    "spike": ("SPIKE_PATH", "spike", True),
    "ovpsim": ("OVPSIM_PATH", "riscvOVPsimPlus.exe", True),
    "sail": ("SAIL_RISCV", "riscv_ocaml_sim_RV64", True),
    "whisper": ("WHISPER_ISS", "", False),
    "renode": ("RENODE_PATH", "", False),
}
IGNORED_TESTLIST_FIELDS = {
    "rtl_test",
    "cmp_opts",
    "sim_opts",
    "no_post_compare",
    "compare_opts",
}
GENERATOR_ONLY_GEN_TESTS = {
    "riscv_scalar_ext_encoding_test",
}

# An illegal-trap CSR allowlist is deliberately narrow. Keep the terms here in
# sync with the testlist documentation contract checked below; a generic
# ``allow`` flag must not silently turn an ordinary ISS failure into success.
ISS_ILLEGAL_REASON_TERMS = (
    "spike",
    "illegal",
)
ISS_ILLEGAL_CSR_TERMS = (
    "custom",
    "trigger",
    "context",
)


YAML_PROBE = r'''import json
import os
import sys

repo = sys.argv[1]
testlist = sys.argv[2]
seed_yaml = sys.argv[3]
result = {"ok": False, "error_kind": "dependency", "entries": [], "seed_map": None}
try:
    import yaml
except Exception as exc:
    result["error"] = "import yaml failed: {}: {}".format(type(exc).__name__, exc)
    print(json.dumps(result))
    raise SystemExit(0)

result["yaml_origin"] = getattr(yaml, "__file__", None)
result["yaml_path"] = list(getattr(yaml, "__path__", []))
result["yaml_version"] = getattr(yaml, "__version__", None)
safe_load = getattr(yaml, "safe_load", None)
yaml_error = getattr(yaml, "YAMLError", None)
if not callable(safe_load) or not isinstance(yaml_error, type) or not issubclass(yaml_error, Exception):
    result["error"] = "import yaml did not resolve to PyYAML with safe_load/YAMLError"
    print(json.dumps(result))
    raise SystemExit(0)

def load_list(path, stack):
    path = os.path.realpath(path)
    if path in stack:
        raise RuntimeError("testlist import cycle: {}".format(" -> ".join(stack + [path])))
    with open(path, "r", encoding="utf-8") as handle:
        data = safe_load(handle)
    if not isinstance(data, list):
        raise TypeError("testlist root must be a list: {}".format(path))
    flattened = []
    for entry in data:
        if not isinstance(entry, dict):
            raise TypeError("testlist entry must be a mapping: {}".format(path))
        if "import" in entry:
            child = str(entry["import"]).replace("<riscv_dv_root>", repo)
            if not os.path.isabs(child):
                child = os.path.join(repo, child)
            flattened.extend(load_list(child, stack + [path]))
        else:
            copied = dict(entry)
            copied["_source"] = path
            flattened.append(copied)
    return flattened

try:
    result["error_kind"] = "input"
    if testlist:
        result["entries"] = load_list(testlist, [])
    if seed_yaml:
        with open(seed_yaml, "r", encoding="utf-8") as handle:
            seed_map = safe_load(handle)
        if not isinstance(seed_map, dict):
            raise TypeError("seed YAML root must be a mapping: {}".format(seed_yaml))
        result["seed_map"] = seed_map
    result["ok"] = True
    result["error_kind"] = None
except Exception as exc:
    result["error"] = "{}: {}".format(type(exc).__name__, exc)
print(json.dumps(result, default=str))
'''


class Report:
    def __init__(self) -> None:
        self.items: list[dict[str, str]] = []

    def add(self, level: str, code: str, message: str) -> None:
        self.items.append({"level": level, "code": code, "message": message})

    def error(self, code: str, message: str) -> None:
        self.add("error", code, message)

    def warning(self, code: str, message: str) -> None:
        self.add("warning", code, message)

    def info(self, code: str, message: str) -> None:
        self.add("info", code, message)

    @property
    def error_count(self) -> int:
        return sum(item["level"] == "error" for item in self.items)

    def counts(self) -> dict[str, int]:
        return {
            level: sum(item["level"] == level for item in self.items)
            for level in ("error", "warning", "info")
        }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Check riscv-dv dependencies, selection and stage contracts."
    )
    parser.add_argument("--repo", required=True, help="riscv-dv repository root")
    parser.add_argument("--target", default="rv32imc", help="predefined target name")
    parser.add_argument("--custom-target", "--custom_target", help="custom target directory")
    parser.add_argument("--testlist", help="testlist path; relative paths use repo root")
    parser.add_argument("--test", default="all", help="exact test name(s), comma-separated")
    parser.add_argument("--steps", default="all", help="all or comma-separated run.py stages")
    parser.add_argument("--simulator", default="vcs")
    parser.add_argument("--iss", default="spike", help="comma-separated ISS names")
    parser.add_argument(
        "--iss-timeout", "--iss_timeout", type=int, default=10,
        help="ISS simulation timeout in seconds; matches run.py --iss_timeout",
    )
    parser.add_argument("--output", help="run output; relative paths use repo root")
    parser.add_argument("--iterations", type=int)
    parser.add_argument("--batch-size", "--batch_size", type=int, default=0)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--start-seed", "--start_seed", type=int)
    parser.add_argument("--seed-yaml", "--seed_yaml", help="prior seed.yaml")
    parser.add_argument("--cmp-opts", "--cmp_opts", default="")
    parser.add_argument("--sim-opts", "--sim_opts", default="",
                        help="global run.py --sim_opts, including NanHu generator plusargs")
    parser.add_argument("--isa", default="")
    parser.add_argument("--mabi", default="")
    parser.add_argument("--co", action="store_true", help="generator compile-only")
    parser.add_argument("--so", action="store_true", help="generator simulation-only")
    parser.add_argument(
        "--skip-spike-check",
        action="store_true",
        help="allow a diagnostic-only partial flow without the mandatory GNU/Spike acceptance gate",
    )
    parser.add_argument("--python", default=sys.executable, help="interpreter used for run.py")
    parser.add_argument("--json", action="store_true", dest="as_json")
    return parser.parse_args()


def repo_path(repo: Path, value: str | None) -> Path | None:
    if value is None:
        return None
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (repo / path).resolve()


def resolve_executable(value: str) -> str | None:
    if not value or any(char.isspace() for char in value):
        return None
    if os.path.sep in value:
        path = Path(value).expanduser()
        return str(path) if path.is_file() and os.access(path, os.X_OK) else None
    return shutil.which(value)


def parse_steps(value: str, report: Report) -> list[str]:
    if value == "all":
        return list(VALID_STEPS)
    tokens = value.split(",")
    unknown = [token for token in tokens if token not in VALID_STEPS]
    if not tokens or unknown or any(not token for token in tokens):
        report.error(
            "STEPS_INVALID",
            "--steps must be 'all' or exact comma-separated values from {} (got {!r})".format(
                ",".join(VALID_STEPS), value
            ),
        )
    if len(tokens) != len(set(tokens)):
        report.warning("STEPS_DUPLICATE", "--steps contains duplicate stage names")
    return [token for token in tokens if token in VALID_STEPS]


def valid_iteration_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def positive_iteration_count(value: Any) -> bool:
    return valid_iteration_count(value) and value > 0


def parse_csr_address(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        csr = value
    elif isinstance(value, str):
        try:
            csr = int(value, 0)
        except ValueError:
            return None
    else:
        return None
    return csr if 0 <= csr <= 0xFFF else None


def probe_yaml(
    python: str, repo: Path, testlist: Path | None, seed_yaml: Path | None, report: Report
) -> dict[str, Any]:
    try:
        result = subprocess.run(
            [python, "-c", YAML_PROBE, str(repo), str(testlist or ""), str(seed_yaml or "")],
            cwd=repo,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        report.error("PYTHON_EXEC", "cannot run interpreter {!r}: {}".format(python, exc))
        return {}
    try:
        payload = json.loads(result.stdout.strip())
    except json.JSONDecodeError:
        detail = (result.stderr or result.stdout).strip()
        report.error("PYTHON_PROBE", "PyYAML probe returned invalid output: {}".format(detail))
        return {}
    if not payload.get("ok"):
        origin = payload.get("yaml_origin") or payload.get("yaml_path") or "<not found>"
        if payload.get("error_kind") == "input":
            inputs = [str(path) for path in (testlist, seed_yaml) if path]
            report.error(
                "YAML_INPUT_INVALID",
                "{}; check YAML syntax, root type, imports, and file access for: {}".format(
                    payload.get("error", "YAML input could not be loaded"),
                    ", ".join(inputs) or "<unspecified input>",
                ),
            )
        else:
            report.error(
                "PYYAML_INVALID",
                "{}; import origin: {}. Install with: {} -m pip install -r {}".format(
                    payload.get("error", "PyYAML probe failed"),
                    origin,
                    python,
                    repo / "requirements.txt",
                ),
            )
        return payload
    report.info(
        "PYYAML_OK",
        "{} imports PyYAML {} from {}".format(
            python, payload.get("yaml_version") or "<unknown version>", payload.get("yaml_origin")
        ),
    )
    return payload


def check_tool_env(name: str, report: Report) -> None:
    value = os.environ.get(name, "")
    resolved = resolve_executable(value)
    if not value:
        report.error("ENV_MISSING", "{} is not set".format(name))
    elif not resolved:
        report.error("TOOL_INVALID", "{}={!r} is not an executable command/path".format(name, value))
    else:
        report.info("TOOL_OK", "{} -> {}".format(name, resolved))


def check_simulator(simulator: str, so: bool, output: Path | None, report: Report) -> None:
    if simulator not in SIMULATOR_TOOLS:
        report.error("SIMULATOR_UNKNOWN", "simulator {!r} is not present in the bundled simulator map".format(simulator))
        return
    if so and simulator == "vcs":
        binary = output / "vcs_simv" if output else None
        if not binary or not binary.is_file() or not os.access(binary, os.X_OK):
            report.error("SIM_CACHE_MISSING", "--so requires executable <output>/vcs_simv from an identical build")
        else:
            report.info("SIM_CACHE_OK", "reusing {}".format(binary))
        return
    if simulator == "dsim":
        check_tool_env("DSIM", report)
        dsim_lib = os.environ.get("DSIM_LIB_PATH", "")
        if not dsim_lib or not Path(dsim_lib).is_dir():
            report.error("DSIM_LIB", "DSIM_LIB_PATH is unset or not a directory")
        else:
            report.info("DSIM_LIB_OK", "DSIM_LIB_PATH -> {}".format(dsim_lib))
        return
    for command in SIMULATOR_TOOLS[simulator]:
        resolved = shutil.which(command)
        if not resolved:
            report.error("SIMULATOR_MISSING", "required simulator command {!r} is not on PATH".format(command))
        else:
            report.info("SIMULATOR_OK", "{} -> {}".format(command, resolved))


def check_spike_zicclsm(spike: str, report: Report) -> None:
    try:
        result = subprocess.run(
            [spike, "--isa={}".format(SPIKE_PROBE_ISA), "/dev/null"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        report.error("SPIKE_ZICCLSM_PROBE", "cannot probe {}: {}".format(spike, exc))
        return

    detail = result.stdout.strip()
    lowered = detail.lower()
    if "bad --isa" in lowered or "unsupported extension" in lowered:
        report.error(
            "SPIKE_ZICCLSM_UNSUPPORTED",
            "{} rejects {}: {}".format(spike, SPIKE_PROBE_ISA, detail or "no diagnostic"),
        )
        return
    if "elf" in lowered and any(marker in lowered for marker in ("map", "open", "load", "invalid")):
        report.info(
            "SPIKE_ZICCLSM_OK",
            "{} accepts {}; the /dev/null probe reached ELF loading".format(spike, SPIKE_PROBE_ISA),
        )
        return
    report.error(
        "SPIKE_ZICCLSM_PROBE",
        "{} did not prove {} support (exit {}): {}".format(
            spike, SPIKE_PROBE_ISA, result.returncode, detail or "no diagnostic"
        ),
    )


def check_iss_tools(iss_names: list[str], report: Report) -> None:
    for iss in iss_names:
        if iss not in ISS_TOOLS:
            report.error("ISS_UNKNOWN", "ISS {!r} is not defined by the bundled ISS map".format(iss))
            continue
        env_name, leaf, value_is_dir = ISS_TOOLS[iss]
        value = os.environ.get(env_name, "")
        if not value:
            report.error("ISS_ENV_MISSING", "{} requires {}".format(iss, env_name))
            continue
        candidate = str(Path(value) / leaf) if value_is_dir else value
        resolved = resolve_executable(candidate)
        if not resolved and iss == "sail" and value_is_dir:
            # XLEN-specific Sail binaries are checked at execution time.
            matches = list(Path(value).glob("riscv_ocaml_sim_RV*"))
            resolved = str(matches[0]) if matches else None
        if not resolved:
            report.error("ISS_TOOL_INVALID", "{} resolves {} to missing executable {}".format(iss, env_name, candidate))
        else:
            report.info("ISS_TOOL_OK", "{} -> {}".format(iss, resolved))
            if iss == "spike":
                check_spike_zicclsm(resolved, report)


def validate_entries(
    entries: list[dict[str, Any]], args: argparse.Namespace, stages: list[str],
    output: Path | None, report: Report
) -> list[dict[str, Any]]:
    by_name: dict[str, dict[str, Any]] = {}
    ignored_usage: dict[str, list[str]] = {}
    for entry in entries:
        name = entry.get("test")
        source = entry.get("_source", "<testlist>")
        if not isinstance(name, str) or not name:
            report.error("TEST_NAME", "entry in {} has no non-empty test name".format(source))
            continue
        if name in by_name:
            report.error("TEST_DUPLICATE", "duplicate test {!r} in {} and {}".format(name, by_name[name].get("_source"), source))
        by_name[name] = entry
        iterations = entry.get("iterations")
        if not valid_iteration_count(iterations):
            report.error("ITERATIONS_SCHEMA", "{} has invalid iterations={!r}".format(name, iterations))
        inputs = [field for field in ("gen_test", "asm_test", "c_test") if field in entry]
        csr_special_case = name == "riscv_csr_test" and not inputs
        if len(inputs) != 1 and not csr_special_case:
            report.error(
                "TEST_INPUT",
                "{} must define exactly one of gen_test/asm_test/c_test (riscv_csr_test may omit all three)".format(name),
            )
        ignored = sorted(IGNORED_TESTLIST_FIELDS.intersection(entry))
        for field_name in ignored:
            ignored_usage.setdefault(field_name, []).append(name)
        if entry.get("no_gcc") == 1 and entry.get("no_iss") != 1:
            report.warning("NO_GCC_WITH_ISS", "{} skips GCC but not ISS; an ELF must come from elsewhere".format(name))
        allow_illegal = entry.get("allow_iss_illegal_instr")
        raw_allowed_csrs = entry.get("iss_allowed_illegal_csrs")
        if allow_illegal is not None:
            if allow_illegal not in (1, True):
                report.error(
                    "ISS_ILLEGAL_FIELD",
                    "{} must set allow_iss_illegal_instr to numeric 1 when used".format(name),
                )
            else:
                if entry.get("no_iss") == 1:
                    report.error(
                        "ISS_ILLEGAL_WITH_NO_ISS",
                        "{} cannot combine allow_iss_illegal_instr with no_iss; Spike must still execute the ELF".format(name),
                    )
                if not isinstance(raw_allowed_csrs, list) or not raw_allowed_csrs:
                    report.error(
                        "ISS_ILLEGAL_CSR_ALLOWLIST",
                        "{} must define a non-empty iss_allowed_illegal_csrs list when allow_iss_illegal_instr is enabled".format(name),
                    )
                else:
                    parsed_csrs = [parse_csr_address(value) for value in raw_allowed_csrs]
                    invalid_csrs = [
                        value for value, parsed in zip(raw_allowed_csrs, parsed_csrs)
                        if parsed is None
                    ]
                    if invalid_csrs:
                        report.error(
                            "ISS_ILLEGAL_CSR_ALLOWLIST",
                            "{} has invalid 12-bit CSR address(es) in iss_allowed_illegal_csrs: {}".format(
                                name, ", ".join(repr(value) for value in invalid_csrs)
                            ),
                        )
                    duplicates = len(parsed_csrs) - len(set(parsed_csrs))
                    if not invalid_csrs and duplicates:
                        report.warning(
                            "ISS_ILLEGAL_CSR_DUPLICATE",
                            "{} repeats {} CSR address(es) in iss_allowed_illegal_csrs".format(
                                name, duplicates
                            ),
                        )
                reason = str(entry.get("iss_illegal_reason", "")).strip()
                description = str(entry.get("description", "")).lower()
                evidence = " ".join((reason.lower(), description))
                missing_terms = [
                    term for term in ISS_ILLEGAL_REASON_TERMS
                    if term not in evidence
                ]
                missing_csr_scope = not any(
                    term in evidence for term in ISS_ILLEGAL_CSR_TERMS
                )
                if missing_terms or missing_csr_scope:
                    report.error(
                        "ISS_ILLEGAL_EXCEPTION_UNDOCUMENTED",
                        "{} allows Spike illegal traps but must document Spike and an expected illegal trap for a custom, trigger or context CSR in description or iss_illegal_reason".format(name),
                    )
        elif raw_allowed_csrs is not None:
            report.error(
                "ISS_ILLEGAL_CSR_WITHOUT_FLAG",
                "{} defines iss_allowed_illegal_csrs without allow_iss_illegal_instr: 1".format(name),
            )

    for field_name, names in sorted(ignored_usage.items()):
        report.info(
            "FIELD_IGNORED",
            "field {!r} is ignored by run.py/downstream-only in {} test(s)".format(field_name, len(names)),
        )

    requested = args.test.split(",")
    if any(token != token.strip() for token in requested):
        report.error("TEST_WHITESPACE", "--test tokens must not contain surrounding whitespace")
    if len(requested) != len(set(requested)):
        report.warning("TEST_DUPLICATE_SELECTION", "--test repeats one or more names; run.py selects each entry only once")
    if args.test == "all":
        selected = [entry for entry in entries if positive_iteration_count(entry.get("iterations"))]
    else:
        selected = []
        for name in requested:
            entry = by_name.get(name)
            if entry is None:
                report.error("TEST_NOT_FOUND", "cannot find exact test {!r}".format(name))
            elif not valid_iteration_count(entry.get("iterations")):
                continue
            elif entry.get("iterations") == 0:
                report.error(
                    "TEST_DISABLED",
                    "{} has iterations: 0; copy the testlist and set a positive value before using --iterations".format(name),
                )
            else:
                selected.append(entry)
    if not selected and not report.error_count:
        report.error("NO_TESTS", "selection has no enabled tests")

    # Report the allowlist only for entries actually being generated. A
    # preflight for one test should not imply relaxed scope for every unrelated
    # entry in the target testlist.
    for entry in selected:
        if entry.get("allow_iss_illegal_instr") in (1, True):
            reason = str(entry.get("iss_illegal_reason", "")).strip()
            allowed_csrs = [
                parse_csr_address(value)
                for value in entry.get("iss_allowed_illegal_csrs", [])
            ]
            allowed_text = ", ".join(
                "0x{:03x}".format(value)
                for value in allowed_csrs if value is not None
            ) or "<invalid or missing>"
            report.warning(
                "SPIKE_ILLEGAL_CSR_ALLOWLIST",
                "{} still runs strict Spike checking; only CSR illegal traps decoded for {} are permitted: {}".format(
                    entry["test"], allowed_text, reason or "see test description"
                ),
            )

    iss_names = args.iss.split(",")
    iss_active = any(stage in stages for stage in ("iss_sim", "iss_cmp"))
    if any(not name or name != name.strip() for name in iss_names):
        if iss_active:
            report.error("ISS_LIST", "--iss must contain non-empty comma-separated names without spaces")
        else:
            report.warning("ISS_OPTION_IGNORED", "invalid --iss list is unused because no ISS stage is selected")
    if "iss_cmp" in stages:
        if len(iss_names) != 2:
            report.error("ISS_CMP_NOOP", "explicit iss_cmp requires exactly two ISS names; run.py otherwise does nothing")
        elif len(set(iss_names)) != 2:
            report.error("ISS_CMP_DUPLICATE", "iss_cmp requires two different ISS implementations")
        unsupported = sorted(set(iss_names) - COMPARE_ISS)
        if unsupported:
            report.error("ISS_CMP_UNSUPPORTED", "compare_iss_log has no parser for: {}".format(", ".join(unsupported)))

    no_iss = [entry["test"] for entry in selected if entry.get("no_iss") == 1]
    if "iss_cmp" in stages and len(iss_names) == 2 and no_iss:
        report.error("ISS_CMP_NO_ISS", "iss_cmp does not skip no_iss tests and will request missing logs: {}".format(", ".join(no_iss)))

    if "gcc_compile" in stages and "gen" not in stages and output:
        for entry in selected:
            if entry.get("no_gcc") == 1:
                continue
            count = effective_iterations(args, entry)
            missing = [output / "asm_test" / "{}_{}.S".format(entry["test"], index) for index in range(count)]
            missing = [path for path in missing if not path.is_file()]
            if missing:
                report.error("ASM_INPUT_MISSING", "gcc_compile lacks {} expected .S file(s) for {}".format(len(missing), entry["test"]))
    if "iss_sim" in stages and "gcc_compile" not in stages and output:
        for entry in selected:
            if entry.get("no_iss") == 1:
                continue
            count = effective_iterations(args, entry)
            missing = [output / "asm_test" / "{}_{}.o".format(entry["test"], index) for index in range(count)]
            missing = [path for path in missing if not path.is_file()]
            if missing:
                report.error("ELF_INPUT_MISSING", "iss_sim lacks {} expected .o ELF file(s) for {}".format(len(missing), entry["test"]))

    for entry in selected:
        effective = effective_iterations(args, entry)
        batches = 1 if args.batch_size == 0 else math.ceil(effective / args.batch_size)
        report.info("TEST_SELECTED", "{}: iterations={}, generator batches={}".format(entry["test"], effective, batches))
    return selected


def effective_iterations(args: argparse.Namespace, entry: dict[str, Any]) -> int:
    iterations = entry.get("iterations")
    if not positive_iteration_count(iterations):
        return 0
    if args.seed is not None and args.iterations in (None, 0):
        return 1
    if args.iterations is not None and args.iterations > 0:
        return args.iterations
    return iterations


def is_generator_only_entry(entry: dict[str, Any]) -> bool:
    return (
        entry.get("no_gcc") == 1
        or entry.get("gen_test") in GENERATOR_ONLY_GEN_TESTS
    )


def entry_generates_elf(args: argparse.Namespace, entry: dict[str, Any]) -> bool:
    if effective_iterations(args, entry) <= 0 or is_generator_only_entry(entry):
        return False
    if any(field in entry for field in ("gen_test", "asm_test", "c_test")):
        return True
    return entry.get("test") == "riscv_csr_test"


def report_spike_gate(
    args: argparse.Namespace, report: Report, code: str, message: str
) -> None:
    if args.skip_spike_check:
        report.warning(
            "{}_BYPASSED".format(code),
            "{} Diagnostic-only bypass is active; this result cannot be used as final acceptance.".format(message),
        )
    else:
        report.error(code, message)


def validate_spike_acceptance(
    selected: list[dict[str, Any]], args: argparse.Namespace,
    stages: list[str], report: Report
) -> None:
    if args.co:
        report.info(
            "SPIKE_GATE_COMPILE_ONLY",
            "explicit --co generator compile-only run is exempt from ELF/Spike acceptance",
        )
        return
    if not selected:
        return

    generator_only = [entry for entry in selected if is_generator_only_entry(entry)]
    if generator_only:
        invalid_stages = sorted(set(stages) - {"gen"})
        if invalid_stages:
            report.error(
                "GENERATOR_ONLY_STAGES",
                "generator-only test(s) {} must run separately with --steps gen; invalid downstream stage(s): {}".format(
                    ", ".join(entry["test"] for entry in generator_only),
                    ", ".join(invalid_stages),
                ),
            )

    elf_entries = [entry for entry in selected if entry_generates_elf(args, entry)]
    if not elf_entries:
        report.info(
            "SPIKE_GATE_GENERATOR_ONLY",
            "selection produces no ELF and is exempt from GNU/Spike acceptance",
        )
        return

    if args.skip_spike_check:
        report.warning(
            "SPIKE_CHECK_DIAGNOSTIC",
            "--skip-spike-check marks this ELF-producing run as diagnostic-only even if all stages are selected",
        )

    missing_stages = sorted(REQUIRED_SPIKE_STAGES - set(stages))
    if missing_stages:
        report_spike_gate(
            args,
            report,
            "SPIKE_FLOW_STAGES",
            "ELF-producing test(s) {} require --steps gen,gcc_compile,iss_sim; missing: {}.".format(
                ", ".join(entry["test"] for entry in elf_entries),
                ", ".join(missing_stages),
            ),
        )

    iss_names = args.iss.split(",")
    if "spike" not in iss_names:
        report_spike_gate(
            args,
            report,
            "SPIKE_REQUIRED",
            "ELF-producing acceptance requires Spike in --iss (use --iss spike).",
        )

    no_iss = [entry["test"] for entry in elf_entries if entry.get("no_iss") == 1]
    if no_iss:
        report_spike_gate(
            args,
            report,
            "SPIKE_NO_ISS",
            "ELF-producing test(s) are marked no_iss and would skip mandatory Spike execution: {}.".format(
                ", ".join(no_iss)
            ),
        )


def validate_seed_map(
    seed_map: dict[str, Any] | None, selected: list[dict[str, Any]],
    args: argparse.Namespace, report: Report
) -> None:
    if args.seed_yaml is None or seed_map is None:
        return
    expected: set[str] = set()
    for entry in selected:
        if entry.get("test") == "riscv_csr_test":
            continue
        count = effective_iterations(args, entry)
        batches = 1 if args.batch_size == 0 else math.ceil(count / args.batch_size)
        expected.update("{}_{}".format(entry["test"], index) for index in range(batches))
    actual = {str(key) for key in seed_map}
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    if missing:
        report.error(
            "SEED_KEYS_MISSING",
            "seed YAML lacks {} expected batch key(s): {}".format(len(missing), ", ".join(missing[:8])),
        )
    else:
        report.info("SEED_KEYS_OK", "seed YAML covers all {} selected batch key(s)".format(len(expected)))
    if extra:
        report.info("SEED_KEYS_EXTRA", "seed YAML has {} unselected key(s), which run.py will ignore".format(len(extra)))


def runner_has_iss_log_name_mismatch(repo: Path) -> bool:
    try:
        source = (repo / "run.py").read_text(encoding="utf-8")
    except OSError:
        return False
    sim_start = source.find("def iss_sim(")
    cmp_start = source.find("def iss_cmp(")
    compare_end = source.find("def compare_iss_log(")
    if min(sim_start, cmp_start, compare_end) < 0:
        return False
    sim_body = source[sim_start:cmp_start]
    cmp_body = source[cmp_start:compare_end]
    return '"{}/{}_{}.log".format(log_dir' in sim_body and '"{}/{}_sim/{}.{}.log".format(' in cmp_body


def validate_compare_inputs(
    repo: Path, selected: list[dict[str, Any]], args: argparse.Namespace,
    stages: list[str], output: Path | None, report: Report
) -> None:
    if "iss_cmp" not in stages or len(args.iss.split(",")) != 2:
        return
    if output is None:
        report.error("ISS_CMP_OUTPUT", "explicit iss_cmp requires --output so both raw log inputs can be verified")
        return
    iss_names = args.iss.split(",")
    expected: list[Path] = []
    for entry in selected:
        for index in range(effective_iterations(args, entry)):
            for iss in iss_names:
                expected.append(output / "{}_sim".format(iss) / "{}.{}.log".format(entry["test"], index))
    missing = [path for path in expected if not path.is_file()]
    if not missing:
        report.info("ISS_CMP_INPUTS_OK", "all {} compare input log(s) already exist".format(len(expected)))
        return
    if "iss_sim" in stages and runner_has_iss_log_name_mismatch(repo):
        report.error(
            "ISS_LOG_NAMING_MISMATCH",
            "current run.py writes underscore ISS logs but iss_cmp reads dot-name logs; {} input(s) will be missing (for example {})".format(
                len(missing), missing[0]
            ),
        )
    elif "iss_sim" not in stages:
        report.error(
            "ISS_CMP_INPUT_MISSING",
            "iss_cmp lacks {} existing raw log input(s) (for example {})".format(len(missing), missing[0]),
        )


def check_directed_catalog(
    python: str, repo: Path, required: set[str], report: Report
) -> None:
    """Use the same parser, catalog and interpreter as the selected runner."""
    probe = """
import json
from pathlib import Path
import yaml
from scripts.directed_catalog import catalog_streams
catalog = Path("yaml/nanhu_directed.yaml")
print(json.dumps(catalog_streams(yaml.safe_load(catalog.read_text(encoding="utf-8")))))
"""
    try:
        result = subprocess.run(
            [python, "-B", "-c", probe], cwd=repo, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20, check=False,
        )
        if result.returncode:
            raise ValueError((result.stderr.strip() or "catalog probe failed").splitlines()[-1])
        streams = json.loads(result.stdout)
        if not isinstance(streams, list) or not streams or not all(isinstance(s, str) for s in streams):
            raise ValueError("expected a nonempty stream list")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        report.error("NANHU_CATALOG", "Cannot load yaml/nanhu_directed.yaml: {}".format(exc))
        return
    missing = required.difference(streams)
    if missing:
        report.error("NANHU_CATALOG_MISSING", "Enable standalone cases in yaml/nanhu_directed.yaml for "
                     + ", ".join(sorted(missing)))
    report.info("NANHU_CATALOG", "Enabled before per-program SV filtering: " + ", ".join(streams))


def check_nanhu_directed(
    args: argparse.Namespace, selected: list[dict[str, Any]], bare: bool, report: Report
) -> None:
    repo = Path(args.repo).expanduser().resolve()
    catalog = (repo / "yaml/nanhu_directed.yaml").resolve()
    check_catalog = False
    required: set[str] = set()
    for entry in selected:
        if "gen_test" not in entry:
            continue
        name = entry["test"]
        # UVM get_arg_value takes the first match. Global sim_opts precede
        # gen_opts in run.py and the short aliases are applied last in SV.
        opts: dict[str, str] = {}
        tokens = (args.sim_opts + " " + str(entry.get("gen_opts", ""))).split()
        for token in tokens:
            if token.startswith("+") and "=" in token:
                key, value = token[1:].split("=", 1)
                opts.setdefault(key, value)
        if "+enable_random_directed_instr" in tokens:
            opts.setdefault("enable_random_directed_instr", "1")
        auto = opts.get("random_directed_instr", opts.get("enable_random_directed_instr")) == "1"
        random_boot = opts.get("random_boot_mode", opts.get("enable_random_boot_mode")) == "1"
        explicit = [value.split(",")[0] for key, value in opts.items()
                    if re.fullmatch(r"(?:directed_instr|stream_name)_\d+", key)]
        checked = {s for s in explicit if s.startswith("riscv_checked_")}
        process = "riscv_process_switch_stream" in explicit
        primary = entry.get("check_primary_stream", False)
        standalone = entry.get("_source") == str(catalog)
        automatic = auto and not explicit and opts.get("no_directed_instr") != "1"
        if automatic or standalone or primary:
            check_catalog = True
        if primary:
            required.update(checked)
            if len(explicit) != 1 or len(checked) != 1 or "directed_instr_0" not in opts:
                report.error("NANHU_PRIMARY", name + " must select one checked +directed_instr_0")
        for field in ("min_checked_hits", "min_process_switch_hits"):
            if field in entry and not valid_iteration_count(entry[field]):
                report.error("NANHU_MIN_HITS", name + " requires an integer >= 0 for " + field)
        needs_checked = primary or positive_iteration_count(entry.get("min_checked_hits"))
        needs_process = positive_iteration_count(entry.get("min_process_switch_hits"))
        single_hart = (opts.get("num_of_harts", "1") == "1" and opts.get("set_mstatus_mprv") != "1"
                       and opts.get("bare_program_mode") != "1")
        fixed_m = single_hart and opts.get("boot_mode", "m") == "m" and not random_boot
        if opts.get("enable_random_phys_layout") == "1":
            if (not single_hart or bare or opts.get("no_data_page") == "1" or
                    opts.get("enable_page_table_exception", "0") != "0" or
                    opts.get("enable_random_pmp_exception") == "1"):
                report.error("NANHU_LAYOUT", name + " needs Sv39/Sv48, one hart, MPRV=0, data pages, "
                             "no bare program, no PMP and no page-table exception injection")
            else:
                report.info("NANHU_LAYOUT", name + " keeps _start at 0x80000000; inspect asm_test/*.phys-layout.json")
        if not (checked or process or needs_checked or needs_process):
            continue
        if (not fixed_m or opts.get("enable_interrupt") == "1" or
                opts.get("enable_nanhu_nmi_handler") == "1" or opts.get("enable_random_pmp_exception") == "1" or
                (bare and (process or needs_process)) or
                ((checked or needs_checked) and (opts.get("no_load_store") == "1" or opts.get("no_data_page") == "1"))):
            report.error("NANHU_DIRECTED_CONFIG", name + " has incompatible native stream settings; "
                         "check M boot, memory, MPRV, IRQ/NMI and PMP")
        if ("riscv_checked_vector_stream" in checked and
                (opts.get("enable_vector_extension") != "1" or opts.get("use_vector_1_0") != "1")):
            report.error("NANHU_DIRECTED_VECTOR", name + " needs +enable_vector_extension=1 +use_vector_1_0=1")
        if (opts.get("no_directed_instr") == "1" or
                (auto and opts.get("random_directed_instr_ratio") == "0") or
                (needs_checked and not (checked or automatic)) or
                (needs_process and not (process or automatic))):
            report.error("NANHU_DIRECTED_DISABLED", name + " cannot inject the required native stream")
    if check_catalog:
        check_directed_catalog(args.python, repo, required, report)


def check_nanhu(
    args: argparse.Namespace, stages: list[str], selected: list[dict[str, Any]], report: Report
) -> None:
    if args.target != "nanhu_v5_1" or args.custom_target:
        return
    if args.simulator == "pyflow":
        report.error("NANHU_PYFLOW", "nanhu_v5_1 is implemented only by the SystemVerilog generator")
    sv48 = "NANHU_V5_1_SV48" in args.cmp_opts
    bare = "NANHU_V5_1_BARE" in args.cmp_opts
    if sv48 and bare:
        report.error("NANHU_MODE_CONFLICT", "Sv48 and Bare compile defines are mutually exclusive")
    mode = "Bare" if bare else "Sv48" if sv48 else "Sv39"
    report.info("NANHU_MODE", "NanHu generator mode: {}; use an output/cache unique to this mode".format(mode))
    check_nanhu_directed(args, selected, bare, report)
    if any("vector" in entry.get("test", "") or "+enable_vector_extension=1" in
           (args.sim_opts + " " + str(entry.get("gen_opts", ""))).split() for entry in selected):
        report.warning("NANHU_VECTOR_ASSUMPTION", "target VLEN=128, ELEN=64 and MAX_LMUL=8 must be confirmed against RTL; smoke disables segment coverage")
    signature_tests = [
        entry["test"] for entry in selected
        if "require_signature_addr=1" in str(entry.get("gen_opts", ""))
    ]
    if signature_tests:
        report.warning("NANHU_SIGNATURE", "signature addresses are integration placeholders for: {}".format(", ".join(signature_tests)))
    if any(entry.get("test") == "nanhu_v5_1_platform_interrupt_example" for entry in selected):
        report.warning("NANHU_MMIO", "platform interrupt example requires the real ACLINT/PLIC map, configuration and IRQ injection")
    if (
        "iss_sim" in stages
        and "spike" in args.iss.split(",")
        and args.iss_timeout > 0
    ):
        if args.iss_timeout < NANHU_MIN_ISS_TIMEOUT:
            report.error(
                "NANHU_ISS_TIMEOUT",
                "NanHu Spike runs require --iss_timeout {} or greater; got {}".format(
                    NANHU_MIN_ISS_TIMEOUT, args.iss_timeout
                ),
            )
        else:
            report.info(
                "NANHU_ISS_TIMEOUT_OK",
                "NanHu Spike timeout is {}s (minimum {}s)".format(
                    args.iss_timeout, NANHU_MIN_ISS_TIMEOUT
                ),
            )
    report.info("NANHU_LOAD", "default linked entry/load address is 0x80000000; raw .bin carries no address")


def main() -> int:
    args = parse_args()
    report = Report()
    repo = Path(args.repo).expanduser().resolve()
    if not repo.is_dir() or not (repo / "run.py").is_file():
        report.error("REPO_INVALID", "{} is not a riscv-dv root containing run.py".format(repo))
    if any(char.isspace() for char in str(repo)):
        report.warning("PATH_WHITESPACE", "repo path contains whitespace; run.py builds several shell command strings")

    stages = parse_steps(args.steps, report)
    if args.co and args.so:
        report.error("CO_SO_CONFLICT", "--co and --so are mutually exclusive")
    if (args.co or args.so) and "gen" not in stages:
        report.error("CO_SO_STAGE", "--co/--so are meaningful only with the gen stage")
    active_stages = ["gen"] if args.co and "gen" in stages else stages
    if args.co and any(stage != "gen" for stage in stages):
        report.warning("CO_STAGES_IGNORED", "--co causes run.py to skip gcc_compile/iss_sim/iss_cmp even when requested")
    if args.co and args.simulator == "pyflow":
        report.error("PYFLOW_CO_NOOP", "pyflow has no generator compile phase; --co would do no useful work")
    if args.so:
        report.warning(
            "CACHE_IDENTITY",
            "--so cannot verify cache identity; source revision, target, simulator, cmp_opts, coverage, experimental mode, and user extension must match",
        )
    if args.iterations is not None and args.iterations < 0:
        report.error("ITERATIONS_CLI", "--iterations must be non-negative")
    if args.batch_size < 0:
        report.error("BATCH_SIZE", "--batch-size must be non-negative")
    if args.iss_timeout <= 0:
        report.error("ISS_TIMEOUT", "--iss-timeout/--iss_timeout must be positive")
    seeds = [("seed", args.seed), ("start_seed", args.start_seed), ("seed_yaml", args.seed_yaml)]
    active_seeds = [name for name, value in seeds if value is not None]
    if len(active_seeds) > 1:
        report.error("SEED_CONFLICT", "use only one seed source, got {}".format(", ".join(active_seeds)))
    if args.seed is not None and args.seed < 0 or args.start_seed is not None and args.start_seed < 0:
        report.error("SEED_NEGATIVE", "seed values must be non-negative")
    if args.seed is not None and args.iterations is not None and args.iterations > 1:
        report.error("FIXED_SEED_ITERATIONS", "--seed is incompatible with --iterations greater than 1")

    custom_target = repo_path(repo, args.custom_target)
    target_dir = custom_target or repo / "target" / args.target
    if not target_dir.is_dir() or not (target_dir / "riscv_core_setting.sv").is_file():
        report.error("TARGET_INVALID", "target settings not found at {}".format(target_dir))
    if args.simulator == "pyflow" and not custom_target:
        pyflow_setting = repo / "pygen" / "pygen_src" / "target" / args.target / "riscv_core_setting.py"
        if not pyflow_setting.is_file():
            report.error("PYFLOW_TARGET_MISSING", "pyflow target settings not found: {}".format(pyflow_setting))
        else:
            report.info("PYFLOW_TARGET_OK", "pyflow target settings: {}".format(pyflow_setting))
    if custom_target and args.simulator == "pyflow":
        report.warning("PYFLOW_CUSTOM_TARGET", "verify the custom Python target import path; run.py does not validate it")
    if custom_target and any(stage in active_stages for stage in ("gcc_compile", "iss_sim")):
        if not args.isa or not args.mabi:
            report.error("CUSTOM_TARGET_ABI", "custom target requires --isa and --mabi for gcc_compile/iss_sim")

    output = repo_path(repo, args.output)
    if output is None:
        report.warning("OUTPUT_DEFAULT", "no --output specified; run.py reuses a date-based directory and does not clean it")
    elif output.exists() and not output.is_dir():
        report.error("OUTPUT_NOT_DIRECTORY", "--output must be a directory path, got {}".format(output))
    elif output.exists() and any(output.iterdir()):
        level = "info" if args.so or "gen" not in active_stages else "warning"
        report.add(level, "OUTPUT_EXISTS", "output is non-empty; verify every consumed artifact belongs to this exact configuration: {}".format(output))

    seed_yaml_path = repo_path(repo, args.seed_yaml) if args.seed_yaml else None
    if args.seed_yaml:
        if not seed_yaml_path or not seed_yaml_path.is_file():
            report.error("SEED_YAML_MISSING", "seed YAML not found: {}".format(seed_yaml_path))
        else:
            report.warning("SEED_REPLAY_SHAPE", "seed YAML does not restore test selection, iterations or batch size; pass the original values explicitly")
    if args.co and active_seeds:
        report.warning("CO_SEED_IGNORED", "--co compiles the generator and ignores seed/test execution")
    if "gen" not in active_stages and active_seeds:
        report.warning("SEED_STAGE_IGNORED", "seed options affect only generator simulation in the gen stage")

    testlist = repo_path(repo, args.testlist) if args.testlist else target_dir / "testlist.yaml"
    if not args.co and not testlist.is_file():
        report.error("TESTLIST_MISSING", "testlist not found: {}".format(testlist))
    payload = probe_yaml(
        args.python,
        repo,
        None if args.co else testlist,
        seed_yaml_path if seed_yaml_path and seed_yaml_path.is_file() and not args.co else None,
        report,
    ) if repo.is_dir() else {}
    selected: list[dict[str, Any]] = []
    if payload.get("ok") and not args.co:
        selected = validate_entries(payload.get("entries", []), args, active_stages, output, report)
        validate_seed_map(payload.get("seed_map"), selected, args, report)
        validate_compare_inputs(repo, selected, args, active_stages, output, report)
    validate_spike_acceptance(selected, args, active_stages, report)

    csr_only = bool(selected) and all(entry.get("test") == "riscv_csr_test" for entry in selected)
    directed_selected = any("asm_test" in entry or "c_test" in entry for entry in selected)
    normal_generator_selected = any("gen_test" in entry for entry in selected)
    if csr_only and "gen" in active_stages:
        report.info("CSR_SCRIPT_GENERATOR", "riscv_csr_test uses gen_csr_test.py and has no simulator log or seed.yaml")
        if active_seeds:
            report.warning("CSR_SEED_IGNORED", "riscv_csr_test generation does not consume the random seed options")

    if "gen" in active_stages and (args.co or normal_generator_selected or not selected):
        check_simulator(args.simulator, args.so, output, report)
    if "gcc_compile" in active_stages or ("gen" in active_stages and directed_selected):
        check_tool_env("RISCV_GCC", report)
        check_tool_env("RISCV_OBJCOPY", report)
    iss_names = args.iss.split(",")
    if "iss_sim" in active_stages or ("gen" in active_stages and directed_selected):
        check_iss_tools([name for name in iss_names if name], report)

    check_nanhu(args, active_stages, selected, report)
    counts = report.counts()
    status = "error" if counts["error"] else "ready_with_warnings" if counts["warning"] else "ready"
    result = {
        "status": status,
        "repo": str(repo),
        "target": args.target,
        "testlist": str(testlist),
        "test": args.test,
        "stages": active_stages,
        "iss_timeout": args.iss_timeout,
        "output": str(output) if output else None,
        "counts": counts,
        "checks": report.items,
    }
    if args.as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print("DV preflight: {}".format(status.upper()))
        print("repo={} target={} test={} stages={}".format(repo, args.target, args.test, ",".join(active_stages)))
        rank = {"error": 0, "warning": 1, "info": 2}
        for item in sorted(report.items, key=lambda item: rank[item["level"]]):
            print("[{level}] {code}: {message}".format(**item))
        print("Summary: {error} error(s), {warning} warning(s), {info} info".format(**counts))
    return 1 if report.error_count else 0


if __name__ == "__main__":
    raise SystemExit(main())
