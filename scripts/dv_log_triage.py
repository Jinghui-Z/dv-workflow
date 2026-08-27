#!/usr/bin/env python3
"""Classify riscv-dv logs by the earliest actionable failure signature."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import sys
from typing import Iterable


LOG_SUFFIXES = {".log", ".out", ".err", ".txt"}
SKIP_DIRS = {
    ".git",
    "__pycache__",
    "test.vdb",
    "vcs_simv.csrc",
    "vcs_simv.daidir",
    "qrun.out",
}


CATEGORY_INFO = {
    "python_yaml_dependency": {
        "priority": 100,
        "summary": "Python dependency/import failure prevents riscv-dv startup or configuration loading.",
        "checks": [
            "Run the yaml import probe with the exact Python used for run.py.",
            "Inspect sys.executable, yaml.__file__/yaml.__path__, and whether safe_load is callable.",
            "Install requirements with that interpreter using 'python -m pip install -r requirements.txt'.",
        ],
    },
    "python_dependency": {
        "priority": 99,
        "summary": "A required Python module is unavailable to the interpreter running riscv-dv.",
        "checks": [
            "Record sys.executable and import the named module with that exact interpreter.",
            "Install the repository requirements with 'python -m pip install -r requirements.txt'.",
            "Inspect PYTHONPATH and local same-name modules if the package is installed but still not imported.",
        ],
    },
    "uvm_constraint": {
        "priority": 95,
        "summary": "The generator failed while solving SystemVerilog constraints.",
        "checks": [
            "Replay the exact batch seed, target, test, cmp_opts, sim_opts, iterations, and batch size.",
            "Read the simulator's extracted constraint set and the first conflicting source locations.",
            "Check target ISA groups, feature enables, XLEN/privilege, vector state, and reserved registers.",
        ],
    },
    "tool_environment": {
        "priority": 93,
        "summary": "A required tool, environment variable, path, or simulator license is unavailable.",
        "checks": [
            "Resolve the exact command template and every environment variable used by it.",
            "Verify executable permissions, PATH, simulator/UVM version, and license availability.",
            "Use a fresh output after the environment is corrected.",
        ],
    },
    "runner_config": {
        "priority": 92,
        "summary": "run.py selection or stage configuration is invalid or incomplete.",
        "checks": [
            "Run dv_preflight.py with the exact target, testlist, test, stages, seed, and output.",
            "Check exact comma-separated names, enabled iterations, and mutually exclusive options.",
            "Use run.py --debug FILE to inspect expanded commands without executing them.",
        ],
    },
    "iss_compare": {
        "priority": 90,
        "summary": "Two ISS traces disagree or the compare stage lacks valid inputs.",
        "checks": [
            "Confirm both raw ISS logs came from the same non-empty ELF and each produced instructions.",
            "Open both normalized CSV files at the first mismatch, then inspect the surrounding raw traces.",
            "Check no_iss filtering and the runner's underscore-versus-dot ISS log naming contract.",
        ],
    },
    "gcc_assembler_link": {
        "priority": 85,
        "summary": "GNU assembly, link, or objcopy rejected a generated program.",
        "checks": [
            "Recover the exact command and record GCC/binutils versions plus final -march/-mabi.",
            "Inspect the first rejected .S line and compare target groups, gen_opts, and GNU ISA options.",
            "After linking, verify the .o is a non-empty RISC-V executable before running objcopy.",
        ],
    },
    "iss_runtime": {
        "priority": 80,
        "summary": "An ISS failed to start, load, or execute the generated ELF.",
        "checks": [
            "Open the child log under <iss>_sim and verify the ELF exists and is non-empty.",
            "Check ISS executable/path, ISA and privilege arguments, load/entry layout, and timeout.",
            "Distinguish an expected architectural illegal-instruction trap from an ISS process failure.",
        ],
    },
    "generator_compile": {
        "priority": 75,
        "summary": "The SystemVerilog generator failed to compile or elaborate.",
        "checks": [
            "Use the first compile/elaboration error before later cascade messages.",
            "Check package/file-list inclusion, target/user-extension include paths, and compile defines.",
            "Re-run generator compile-only in a fresh output directory.",
        ],
    },
    "generator_runtime": {
        "priority": 73,
        "summary": "The simulator reported a non-UVM error while running the generator.",
        "checks": [
            "Replay the exact seed and inspect the first simulator Error/Fatal identifier with its context.",
            "Separate simulator runtime/PLI/assertion failures from UVM report messages and constraint errors.",
            "Check that the simulator executable matches the current source, target, and compile options.",
        ],
    },
    "uvm_failure": {
        "priority": 70,
        "summary": "Generator simulation reported a UVM warning/error/fatal or TEST FAILED.",
        "checks": [
            "Find the first UVM event before the report summary and preserve the exact seed.",
            "Require TEST PASSED, no TEST FAILED, and zero UVM warning/error/fatal counts.",
            "Verify the expected .S files are new, non-empty, and contain the intended feature.",
        ],
    },
    "stage_command_failure": {
        "priority": 60,
        "summary": "A stage command returned an error without a more specific signature in this log.",
        "checks": [
            "Inspect the child log or earlier output from the same command; the wrapper line is not root cause.",
            "Recover the expanded command and rerun only the inferred stage with the same inputs.",
        ],
    },
}


@dataclass
class Evidence:
    path: str
    line: int
    text: str

    def as_dict(self) -> dict[str, object]:
        return {"path": self.path, "line": self.line, "text": self.text}


@dataclass
class Finding:
    category: str
    stage: str
    confidence: str
    evidence: list[Evidence] = field(default_factory=list)

    @property
    def priority(self) -> int:
        return int(CATEGORY_INFO[self.category]["priority"])

    def as_dict(self) -> dict[str, object]:
        meta = CATEGORY_INFO[self.category]
        return {
            "category": self.category,
            "stage": self.stage,
            "confidence": self.confidence,
            "priority": self.priority,
            "summary": meta["summary"],
            "evidence": [item.as_dict() for item in self.evidence],
            "next_checks": meta["checks"],
        }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Classify riscv-dv dependency, generator, GCC, ISS, and compare logs."
    )
    parser.add_argument("paths", nargs="+", help="log file(s), output directory, or '-' for stdin")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--max-evidence", type=int, default=5, help="evidence lines per finding")
    parser.add_argument("--max-bytes", type=int, default=64 * 1024 * 1024, help="bytes read per log")
    return parser.parse_args()


def collect_files(values: Iterable[str]) -> tuple[list[Path], str | None]:
    files: list[Path] = []
    stdin_text: str | None = None
    for value in values:
        if value == "-":
            stdin_text = sys.stdin.read()
            continue
        path = Path(value).expanduser().resolve()
        if path.is_file():
            files.append(path)
            continue
        if not path.is_dir():
            continue
        for root, dirs, names in os.walk(path):
            dirs[:] = [name for name in dirs if name not in SKIP_DIRS and not name.endswith((".csrc", ".daidir"))]
            for name in names:
                candidate = Path(root) / name
                if candidate.suffix.lower() in LOG_SUFFIXES or name == "iss_regr.log":
                    files.append(candidate)
    unique = sorted(set(files), key=lambda item: str(item))
    return unique, stdin_text


def read_numbered(path: Path, max_bytes: int) -> tuple[list[tuple[int, str]], bool]:
    size = path.stat().st_size
    if size <= max_bytes:
        text = path.read_text(encoding="utf-8", errors="replace")
        return list(enumerate(text.splitlines(), start=1)), False
    half = max(1, max_bytes // 2)
    with path.open("rb") as handle:
        head = handle.read(half)
        handle.seek(max(0, size - half))
        tail = handle.read(half)
    total_lines = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            total_lines += chunk.count(b"\n")
    head_lines = head.decode("utf-8", errors="replace").splitlines()
    tail_lines = tail.decode("utf-8", errors="replace").splitlines()
    if size > half and tail_lines:
        tail_lines = tail_lines[1:]
    numbered = list(enumerate(head_lines, start=1))
    tail_start = max(len(head_lines) + 1, total_lines - len(tail_lines) + 1)
    numbered.extend((tail_start + index, line) for index, line in enumerate(tail_lines))
    return numbered, True


def path_stage(path_label: str) -> str:
    path = Path(path_label)
    name = path.name.lower()
    parent = path.parent.name.lower()
    if name == "iss_regr.log":
        return "iss_cmp"
    if parent.endswith("_sim"):
        return "iss_sim"
    if name.startswith("sim_") and name.endswith(".log"):
        return "generator_sim"
    if name in {"compile.log", "optimize.log", "qrun_compile_optimize.log"}:
        return "generator_compile"
    return "unknown"


def anchor_stage(line: str, current: str) -> str:
    if "Building RISC-V instruction generator" in line:
        return "generator_compile"
    if "Running RISC-V instruction generator" in line:
        return "generator_sim"
    if re.search(r"\bCompiling\s+\S+\.S\b", line) or "Converting to " in line:
        return "gcc_compile"
    if re.search(r"\bRunning\s+\S+\s+sim:", line) or "Running ISS simulation:" in line:
        return "iss_sim"
    if "Comparing ISS sim result" in line or "ISS regression report is saved" in line:
        return "iss_cmp"
    if "TEST PASSED" in line or "TEST FAILED" in line or "UVM Report Summary" in line:
        return "generator_sim"
    return current


def match_line(line: str, stage: str) -> tuple[str, str, str] | None:
    if re.search(r"AttributeError:\s+module ['\"]yaml['\"] has no attribute ['\"](?:safe_load|YAMLError)['\"]", line):
        return "python_yaml_dependency", "dependency", "high"
    if "PyYAML is unavailable" in line and "import yaml" in line:
        return "python_yaml_dependency", "dependency", "high"
    if re.search(r"ModuleNotFoundError:\s+No module named", line):
        return "python_dependency", "dependency", "high"

    if re.search(r"Error-\[CNST-[^]]+\]", line) or re.search(
        r"Solver failed when solving|Constraints? (?:are |is )?inconsistent|Randomization failed!|randomize\(\).*failed",
        line,
        re.IGNORECASE,
    ):
        return "uvm_constraint", "generator_sim", "high"

    if re.search(r"^\s*\[FAILED\]:\s+\d+\s+matched,\s+[1-9]\d*\s+mismatch", line):
        return "iss_compare", "iss_cmp", "high"
    if re.search(r"^\s*Mismatch\[\d+\]:", line):
        return "iss_compare", "iss_cmp", "high"
    if re.search(r"^\s*\d+\s+PASSED,\s+[1-9]\d*\s+FAILED\s*$", line):
        return "iss_compare", "iss_cmp", "high"
    if stage == "iss_cmp" and re.search(r"No Instructions in logfile|trace.*(?:empty|missing)", line, re.IGNORECASE):
        return "iss_compare", "iss_cmp", "high"

    if re.search(r"(?:\.S|\{standard input\}):\d+(?::\d+)?:\s+(?:Fatal )?Error:", line):
        return "gcc_assembler_link", "gcc_compile", "high"
    if re.search(r"\bError:\s+(?:unrecognized opcode|illegal operands)", line, re.IGNORECASE):
        return "gcc_assembler_link", "gcc_compile", "high"
    if re.search(r"riscv\S*-(?:gcc|as|ld|objcopy):\s+(?:fatal )?error:|undefined reference to|collect2: error: ld returned", line, re.IGNORECASE):
        return "gcc_assembler_link", "gcc_compile", "high"
    if stage == "gcc_compile" and re.search(r"(?:fatal )?error:|Cannot find assembly test", line, re.IGNORECASE):
        return "gcc_assembler_link", "gcc_compile", "medium"

    if re.search(r"Please set the environment variable|command not found|License checkout failed|Unable to checkout.*license|FLEXlm Error|Cannot find license file", line, re.IGNORECASE):
        return "tool_environment", stage if stage != "unknown" else "dependency", "high"
    if re.search(r"Unsupported pre-defined target|Cannot find .* in .*testlist|argument -co is not allowed with argument -so", line):
        return "runner_config", "configuration", "high"

    if stage == "iss_sim" and re.search(
        r"error: bad --isa option|terminate called after throwing|could not open .*\.o|Segmentation fault|Aborted|core dumped|Timeout\[|ERROR return code",
        line,
        re.IGNORECASE,
    ):
        return "iss_runtime", "iss_sim", "high"

    if stage == "generator_sim" and re.search(r"Timeout\[|simulation timed?\s*out", line, re.IGNORECASE):
        return "generator_runtime", "generator_sim", "high"

    if re.search(r"^\s*(?:Error|Fatal)-\[(?!CNST-)[^]]+\]", line):
        if stage == "generator_sim":
            return "generator_runtime", "generator_sim", "high"
        if stage == "iss_sim":
            return "iss_runtime", "iss_sim", "medium"
        return "generator_compile", "generator_compile", "high"
    if stage == "generator_compile" and re.search(
        r"^\s*\*\*\s+(?:Error|Fatal):|(?:xmvlog|xmelab|xrun).*\*[EF],|syntax error|compilation terminated",
        line,
        re.IGNORECASE,
    ):
        return "generator_compile", "generator_compile", "high"

    severity = re.search(r"^\s*UVM_(WARNING|ERROR|FATAL)\s*:\s*(\d+)\s*$", line)
    if severity and int(severity.group(2)) > 0:
        return "uvm_failure", "generator_sim", "high"
    if re.search(r"^\s*UVM_(?:WARNING|ERROR|FATAL)\s+(?!:)", line) or "TEST FAILED" in line:
        return "uvm_failure", "generator_sim", "high"

    if "ERROR return code" in line or re.search(r"^\s*Traceback \(most recent call last\):", line):
        return "stage_command_failure", stage, "low"
    return None


def add_finding(
    findings: dict[tuple[str, str], Finding], category: str, stage: str,
    confidence: str, evidence: Evidence, max_evidence: int
) -> None:
    key = (category, stage)
    finding = findings.setdefault(key, Finding(category, stage, confidence))
    if confidence == "high":
        finding.confidence = "high"
    if len(finding.evidence) < max_evidence:
        signature = (evidence.path, evidence.line, evidence.text)
        if all((old.path, old.line, old.text) != signature for old in finding.evidence):
            finding.evidence.append(evidence)


def analyze_log(
    path_label: str, lines: list[tuple[int, str]], findings: dict[tuple[str, str], Finding],
    successes: set[str], notes: list[str], max_evidence: int
) -> dict[str, object]:
    default_stage = path_stage(path_label)
    current_stage = default_stage
    text = "\n".join(line for _, line in lines)
    local_successes: set[str] = set()
    matched_failure = False

    if "FileNotFoundError" in text and re.search(r"iss_cmp|compare_iss_log|iss_regr|_sim/.+\.log", text):
        evidence_line = next(((number, line) for number, line in lines if "FileNotFoundError" in line), lines[0] if lines else (1, "FileNotFoundError"))
        add_finding(
            findings, "iss_compare", "iss_cmp", "high",
            Evidence(path_label, evidence_line[0], evidence_line[1].strip()[:500]), max_evidence,
        )
        matched_failure = True

    stages_by_line: list[tuple[int, str, str]] = []
    for number, line in lines:
        anchored = anchor_stage(line, current_stage)
        if default_stage == "unknown" or current_stage == "unknown":
            current_stage = anchored
        elif anchored != current_stage and any(
            marker in line for marker in (
                "Building RISC-V instruction generator", "Running RISC-V instruction generator",
                "Compiling ", "Converting to ",
                "Comparing ISS sim result", "TEST PASSED", "TEST FAILED"
            )
        ) or re.search(r"\bRunning\s+\S+\s+sim:|Running ISS simulation:", line):
            current_stage = anchored
        stages_by_line.append((number, line, current_stage))
        matched = match_line(line, current_stage)
        if matched:
            category, stage, confidence = matched
            add_finding(
                findings, category, stage, confidence,
                Evidence(path_label, number, line.strip()[:500]), max_evidence,
            )
            matched_failure = True

    uvm_counts: dict[str, int] = {}
    for _, line, _ in stages_by_line:
        match = re.search(r"^\s*UVM_(WARNING|ERROR|FATAL)\s*:\s*(\d+)\s*$", line)
        if match:
            uvm_counts[match.group(1)] = int(match.group(2))
    has_pass = any("TEST PASSED" in line for _, line, _ in stages_by_line)
    has_failed = any("TEST FAILED" in line for _, line, _ in stages_by_line)
    if has_pass and not has_failed and all(uvm_counts.get(name) == 0 for name in ("WARNING", "ERROR", "FATAL")):
        local_successes.add("generator_sim")
    elif has_pass and not has_failed and not all(name in uvm_counts for name in ("WARNING", "ERROR", "FATAL")):
        notes.append("{}: TEST PASSED is present but the complete UVM severity summary is missing.".format(path_label))

    if default_stage == "generator_compile" and re.search(
        r"CPU time:.*compile.*elab.*link|\bvcs_simv up to date\b", text, re.IGNORECASE
    ):
        local_successes.add("generator_compile")

    if (
        "TEST GENERATION DONE" in text
        and "TEST GENERATED USING SEED VALUE" in text
        and not re.search(r"^\s*UVM_(?:INFO|WARNING|ERROR|FATAL)\b", text, re.MULTILINE)
    ):
        local_successes.add("pyflow_generator")

    for match in re.finditer(r"^\s*\[PASSED\]:\s+(\d+)\s+matched\s*$", text, re.MULTILINE):
        if int(match.group(1)) > 0:
            local_successes.add("iss_cmp")
        else:
            notes.append("{}: compare reported [PASSED] with zero matched instructions; result is inconclusive.".format(path_label))
    if re.search(r"^\s*0\s+PASSED,\s*0\s+FAILED\s*$", text, re.MULTILINE):
        notes.append("{}: ISS summary is 0 PASSED, 0 FAILED; no comparison was proven.".format(path_label))

    successes.update(local_successes)
    if matched_failure:
        source_status = "failed"
    elif local_successes:
        source_status = "passed"
    else:
        source_status = "inconclusive"
        if not lines or not text.strip():
            notes.append("{}: log is empty.".format(path_label))
        else:
            notes.append("{}: no explicit failure or complete success marker was found.".format(path_label))
    observed_stages = sorted({stage for _, _, stage in stages_by_line if stage != "unknown"})
    if default_stage != "unknown" and default_stage not in observed_stages:
        observed_stages.append(default_stage)
    return {
        "status": source_status,
        "successful_scopes": sorted(local_successes),
        "stages": sorted(observed_stages),
    }


def main() -> int:
    args = parse_args()
    if args.max_evidence < 1 or args.max_bytes < 1024:
        print("--max-evidence must be positive and --max-bytes must be at least 1024", file=sys.stderr)
        return 2
    files, stdin_text = collect_files(args.paths)
    if not files and stdin_text is None:
        print("No readable log files found", file=sys.stderr)
        return 2

    findings: dict[tuple[str, str], Finding] = {}
    successes: set[str] = set()
    notes: list[str] = []
    scanned: list[dict[str, object]] = []
    for path in files:
        try:
            lines, truncated = read_numbered(path, args.max_bytes)
        except OSError as exc:
            notes.append("{}: cannot read: {}".format(path, exc))
            scanned.append({
                "path": str(path), "lines_examined": 0, "truncated": False,
                "status": "inconclusive", "successful_scopes": [], "stages": [],
            })
            continue
        if truncated:
            notes.append("{}: log exceeded --max-bytes; only head and tail were classified.".format(path))
        source_result = analyze_log(str(path), lines, findings, successes, notes, args.max_evidence)
        if truncated and source_result["status"] == "passed":
            source_result["status"] = "inconclusive"
        scanned.append({
            "path": str(path), "lines_examined": len(lines), "truncated": truncated,
            **source_result,
        })
    if stdin_text is not None:
        lines = list(enumerate(stdin_text.splitlines(), start=1))
        source_result = analyze_log("<stdin>", lines, findings, successes, notes, args.max_evidence)
        scanned.append({
            "path": "<stdin>", "lines_examined": len(lines), "truncated": False,
            **source_result,
        })

    ordered = sorted(
        findings.values(),
        key=lambda item: (-item.priority, item.evidence[0].path if item.evidence else "", item.evidence[0].line if item.evidence else 0),
    )
    # A specific signature makes wrapper tracebacks secondary noise.
    if any(item.category != "stage_command_failure" for item in ordered):
        ordered = [item for item in ordered if item.category != "stage_command_failure"]
    has_inconclusive_source = any(item.get("status") == "inconclusive" for item in scanned)
    status = (
        "failed" if ordered
        else "passed" if successes and not has_inconclusive_source
        else "inconclusive"
    )
    result = {
        "status": status,
        "primary": ordered[0].as_dict() if ordered else None,
        "findings": [item.as_dict() for item in ordered],
        "successful_scopes": sorted(successes),
        "notes": list(dict.fromkeys(notes)),
        "scanned": scanned,
    }

    if args.as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print("DV log triage: {}".format(status.upper()))
        if ordered:
            primary = ordered[0]
            meta = CATEGORY_INFO[primary.category]
            print("Primary: {} (stage={}, confidence={})".format(primary.category, primary.stage, primary.confidence))
            print("Summary: {}".format(meta["summary"]))
            print("Evidence:")
            for evidence in primary.evidence:
                print("  {}:{}: {}".format(evidence.path, evidence.line, evidence.text))
            print("Next checks:")
            for check in meta["checks"]:
                print("  - {}".format(check))
            if len(ordered) > 1:
                print("Other findings: {}".format(", ".join(
                    "{}@{}".format(item.category, item.stage) for item in ordered[1:]
                )))
        if successes:
            print("Successful scopes observed: {}".format(", ".join(sorted(successes))))
        for note in dict.fromkeys(notes):
            print("Note: {}".format(note))
        print("Scanned {} log source(s).".format(len(scanned)))
    return 1 if status == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
