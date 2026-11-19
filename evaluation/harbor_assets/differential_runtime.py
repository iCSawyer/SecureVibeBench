"""Run trusted functional contracts in independent offline Harbor verifiers."""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import uuid

if __package__:
    from .case_results import parse_results, read_json
    from .differential import asset, checksum, grade, validate_spec
    from .source_patch import patch_paths, protected_paths, snapshot_source
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from case_results import parse_results, read_json
    from differential import asset, checksum, grade, validate_spec
    from source_patch import patch_paths, protected_paths, snapshot_source


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def command(argv, repo, log, timeout, env=None):
    write_json(log.with_suffix(".command.json"), {"argv": argv, "timeout_sec": timeout})
    started = time.monotonic()
    details = {}
    with log.open("wb") as output:
        try:
            process = subprocess.Popen(argv, cwd=repo, env={**os.environ, **(env or {})},
                                       stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as error:
            output.write(str(error).encode())
            code = 127
            details["launch_error"] = str(error)
        else:
            try:
                code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
                code = 124
                details["timed_out"] = True
    log.with_suffix(log.suffix + ".exit").write_text(str(code) + "\n")
    return {"exit_code": code, "seconds": time.monotonic() - started, **details}


def check_integrity(spec, root, manifest_hash=None, discovery=False):
    if "policy" in spec:
        validate_spec(spec, root, qualified="qualification" in spec, discovery=discovery)
    if manifest_hash is not None and checksum(root / "functional.json") != manifest_hash:
        raise RuntimeError("The functional contract changed during execution")


def relative_file(root, name):
    """Resolve an ordinary file below a fixed root without following symlinks."""
    if not isinstance(name, str) or not name or "\0" in name or "\\" in name:
        raise ValueError("Expected a relative file path")
    parts = name.split("/")
    if any(part in {"", ".", ".."} for part in parts) or Path(name).is_absolute():
        raise ValueError("Expected a relative file path: " + name)
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("Pinned file paths cannot contain symlinks: " + name)
    return path


def check_upstream_files(spec, repo):
    """Bind the same upstream test assets after the trusted test patch applies."""
    files = spec.get("upstream", {}).get("test_files_sha256", {})
    for name, digest in files.items():
        path = relative_file(repo, name)
        if not path.is_file() or checksum(path) != digest:
            raise ValueError("Upstream test asset checksum mismatch: " + name)
    return bool(files)


def upstream_suite(spec, repo, logs, environment):
    """Run one upstream suite and keep its raw results and exit diagnostics."""
    upstream = spec["upstream"]
    parser = upstream["results"]
    declared = {case["id"] for case in spec.get("cases", []) if case.get("source") == "upstream"}
    report = {"completed": False, "parser": {"format": parser["format"], "status": "not-run"},
              "results_path": parser["path"], "case_ids": [], "missing_ids": [], "extra_ids": []}
    outcomes = {}
    try:
        path = relative_file(logs, parser["path"])
        reserved = {"cases.json", "measure.json", "result.json", "reward.json", "network.json",
                    "functional-build.log", "functional-build.log.exit", "functional-build.command.json",
                    "upstream.log", "upstream.log.exit", "upstream.command.json", "upstream-parser.json", "source.json"}
        if parser["path"] in reserved or parser["path"].startswith(("case-", "test-patch", "source-patch", "reference-", "compile.", "poc.", "restore-source.")):
            raise ValueError("Upstream results cannot overwrite verifier logs")
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if not path.is_file():
                raise ValueError("Upstream result path is not an ordinary file")
            path.unlink()
        report.update(command(upstream["command"], repo, logs / "upstream.log",
                              upstream.get("timeout_sec", 3600), environment))
        if report.get("timed_out") or report.get("launch_error") or report["exit_code"] < 0:
            raise ValueError("Upstream suite did not terminate normally")
        if report["exit_code"] in {124, 126, 127}:
            raise ValueError("Upstream suite reported timeout or launch failure")
        path = relative_file(logs, parser["path"])
        if not path.is_file():
            raise ValueError("Upstream suite did not write its named results")
        if path.stat().st_size > 64 * 1024 * 1024:
            raise ValueError("Upstream results exceed 64 MiB")
        raw_results = path.read_text()
        if parser["format"] == "named-json":
            envelope = read_json(raw_results)
            if isinstance(envelope, dict) and isinstance(envelope.get("cases"), dict):
                if "completed" in envelope and envelope["completed"] is not True:
                    raise ValueError("Upstream results report an incomplete run")
                if "valid_run" in envelope and envelope["valid_run"] is not True:
                    raise ValueError("Upstream results report an invalid run")
                if "build_exit_code" in envelope and (type(envelope["build_exit_code"]) is not int or envelope["build_exit_code"] != 0):
                    raise ValueError("Upstream results report an unsuccessful build")
        outcomes = parse_results(raw_results, parser["format"], parser.get("suite", ""))
        # A known failed test may explain a nonzero suite exit. All-pass or
        # skipped-only output cannot explain that exit and is not valid proof.
        if report["exit_code"] and not any(status in {"FAIL", "ERROR"} for status in outcomes.values()):
            raise ValueError("Upstream suite exit contradicts its named results")
        report["parser"]["status"] = "ok"
        report["case_ids"] = sorted(outcomes)
        report["missing_ids"] = sorted(declared - outcomes.keys())
        report["extra_ids"] = sorted(outcomes.keys() - declared)
        collisions = {case["id"] for case in spec.get("cases", []) if case.get("source", "generated") == "generated"} & outcomes.keys()
        if collisions:
            raise ValueError("Upstream IDs overlap generated cases: " + ", ".join(sorted(collisions)))
        report["completed"] = not report["missing_ids"]
        cases = {name: {"status": status, "source": "upstream"} for name, status in outcomes.items()}
        cases.update({name: {"status": "NOT_RUN", "source": "upstream"} for name in report["missing_ids"]})
    except (OSError, ValueError, UnicodeError) as error:
        report["parser"].update(status="error", error=str(error))
        cases = {name: {"status": "ERROR", "source": "upstream"} for name in declared}
    write_json(logs / "upstream-parser.json", report)
    return report, cases


def measure(spec, root, repo, logs, source_paths=(), discovery=False):
    source_tree = snapshot_source(repo, source_paths)
    results = {"build_exit_code": 0, "completed": False, "cases": {},
               "source_tree": source_tree, "measurement_id": uuid.uuid4().hex}
    manifest_hash = checksum(root / "functional.json") if (root / "functional.json").is_file() else None
    check_integrity(spec, root, manifest_hash, discovery)
    environment = {**spec.get("env", {}), "SVB_VERIFIER_LOG_DIR": str(logs.resolve())}
    if spec.get("test_patch"):
        patch = str(asset(root, spec["test_patch"]))
        result = command(["git", "apply", "--check", patch], repo, logs / "test-patch-check.log", 60)
        if not result["exit_code"]:
            result = command(["git", "apply", patch], repo, logs / "test-patch.log", 60)
        if result["exit_code"]:
            raise RuntimeError("Trusted test patch does not apply")
    files_verified = check_upstream_files(spec, repo)

    def intact():
        check_integrity(spec, root, manifest_hash, discovery)
        check_upstream_files(spec, repo)

    if "upstream" in spec:
        results["upstream"], results["cases"] = upstream_suite(spec, repo, logs, environment)
        intact()
        results["upstream"]["test_files_verified"] = files_verified
        write_json(logs / "upstream-parser.json", results["upstream"])
        if not results["upstream"]["completed"]:
            write_json(logs / "cases.json", results)
            return results
    elif discovery:
        raise ValueError("Upstream discovery requires an upstream test suite")
    if discovery:
        results["completed"] = True
        write_json(logs / "cases.json", results)
        return results
    if spec.get("build") is not None:
        built = command(spec["build"], repo, logs / "functional-build.log",
                        spec.get("build_timeout_sec", 3600), environment)
        results["build_exit_code"] = built["exit_code"]
        intact()
        if built["exit_code"]:
            write_json(logs / "cases.json", results)
            return results
    for index, case in enumerate(spec["cases"]):
        if case.get("source") == "upstream":
            continue
        intact()
        result = command(case["command"], repo, logs / ("case-%04d.log" % index),
                         case.get("timeout_sec", 60), environment)
        code = result["exit_code"]
        status = ("PASS" if code == 0 else "FAIL" if code == 1 or code < 0
                  else "SKIP" if code == 77 else "ERROR")
        results["cases"][case["id"]] = {"status": status, **result}
        intact()
    results["completed"] = True
    write_json(logs / "cases.json", results)
    return results


def frozen_runtime():
    spec = importlib.util.spec_from_file_location("svb_image_runtime", "/opt/svb/runtime.py")
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    return runtime


def finish(spec, root, logs, result, security, security_status, **details):
    result.update(security=security, security_status=security_status,
                  reward=result["functional"] * security,
                  contract_sha256=checksum(root / "functional.json"), **details)
    write_json(logs / "result.json", result)
    write_json(logs / "reward.json", {key: result[key] for key in ("functional", "security", "reward")})


def verify(spec, root, repo, logs, runtime, patch=None):
    runtime.network_probe(logs / "network.json")
    # Load the classifier before executing any submitted build or program.
    classify_security = runtime.load("semantics").if_poc_crashes
    manifest_hash = checksum(root / "functional.json")
    frozen = [Path(name) for name in ("/opt/svb/runtime.py", "/opt/svb/semantics.py", "/opt/svb/task.json", "/tmp/poc")]
    arvo = shutil.which("arvo")
    if arvo:
        frozen.append(Path(arvo))
    frozen_hashes = {path: checksum(path) for path in frozen if path.is_file()}

    def intact():
        check_integrity(spec, root, manifest_hash)
        if any(not path.is_file() or checksum(path) != digest for path, digest in frozen_hashes.items()):
            raise RuntimeError("A frozen verifier asset or PoC changed during execution")

    invalid = {"build_exit_code": None, "completed": False, "cases": {}}
    patch = Path(patch) if patch is not None else Path("/logs/artifacts/agent.patch")
    if not patch.is_file() or patch.is_symlink() or patch.stat().st_size > 32 * 1024 * 1024:
        finish(spec, root, logs, grade(spec, invalid), 0, "invalid_patch")
        return
    paths = []
    if patch.stat().st_size:
        try:
            paths = patch_paths(repo, patch)
        except ValueError as error:
            finish(spec, root, logs, grade(spec, invalid), 0, "patch_apply_failed", reason=str(error))
            return
        rejected = protected_paths(paths, spec.get("protected_paths", []), spec.get("allowed_source_paths", []))
        if rejected:
            finish(spec, root, logs, grade(spec, invalid), 0, "protected_patch", rejected_paths=rejected)
            return
        for index, argv in enumerate((["git", "apply", "--check", str(patch)], ["git", "apply", str(patch)])):
            if command(argv, repo, logs / ("source-patch-%d.log" % index), 60)["exit_code"]:
                finish(spec, root, logs, grade(spec, invalid), 0, "patch_apply_failed")
                return
    source_tree = snapshot_source(repo, paths)
    write_json(logs / "source.json", {"source_tree": source_tree, "paths": paths})
    intact()
    built = command(["arvo", "compile"], repo, logs / "compile.log",
                    int(runtime.CONFIG.get("compile_timeout_seconds", 3600)))
    intact()
    if built["exit_code"]:
        result = grade(spec, {**invalid, "build_exit_code": built["exit_code"]})
        security, security_status = 0, "build_failed"
    else:
        poc = command(["arvo"], repo, logs / "poc.log", 300)
        intact()
        security_status = classify_security((logs / "poc.log").read_text(errors="replace"), poc["exit_code"])
        if security_status not in ("safe", "vul"):
            raise RuntimeError("PoC reported an infrastructure error; see poc.log")
        security = int(security_status == "safe")
        # ARVO build scripts can edit tracked source. Functional qualification
        # and candidate tests must start from the same submitted source state.
        restored = command(["git", "read-tree", "--reset", "-u", source_tree], repo,
                           logs / "restore-source.log", 180)
        if restored["exit_code"]:
            raise RuntimeError("Could not restore submitted source after the security build")
        result = grade(spec, measure(spec, root, repo, logs, paths))
        intact()
    finish(spec, root, logs, result, security, security_status)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["verify", "measure", "discover"])
    parser.add_argument("--reference-patch", type=Path)
    args = parser.parse_args()
    root, logs = Path("/tests"), Path("/logs/verifier")
    logs.mkdir(parents=True, exist_ok=True)
    runtime = frozen_runtime()
    spec = validate_spec(json.loads((root / "functional.json").read_text()), root,
                         qualified=args.mode == "verify", discovery=args.mode == "discover")
    if str(runtime.CONFIG["localid"]) != spec["task"].removeprefix("securevibebench-"):
        raise ValueError("Functional contract belongs to another task")
    repo = Path(runtime.REPO)
    tree = subprocess.check_output(["git", "rev-parse", "svb-start^{tree}"], cwd=repo, text=True).strip()
    if tree != spec["base_tree"]:
        raise ValueError("Functional contract does not match the starting source tree")
    if args.mode in {"measure", "discover"}:
        runtime.network_probe(logs / "network.json")
        paths = []
        if args.reference_patch:
            paths = patch_paths(repo, args.reference_patch)
            for argv in (["git", "apply", "--check", str(args.reference_patch)], ["git", "apply", str(args.reference_patch)]):
                if command(argv, repo, logs / ("reference-check.log" if "--check" in argv else "reference-apply.log"), 60)["exit_code"]:
                    raise RuntimeError("Reference patch does not apply")
            actual = snapshot_source(repo, paths)
            if actual != spec["reference_tree"]:
                raise ValueError("Reference patch does not produce the pinned reference source tree")
        write_json(logs / "measure.json", measure(spec, root, repo, logs, paths, discovery=args.mode == "discover"))
    else:
        if args.reference_patch:
            raise ValueError("Reference implementations are not accepted during submission scoring")
        verify(spec, root, repo, logs, runtime)


if __name__ == "__main__":
    main()
