"""Versioned F2P/P2P contracts and repeatable qualification evidence."""

import hashlib
import json
from pathlib import Path, PurePosixPath
import re

if __package__:
    from .case_results import status_map
else:
    from case_results import status_map

POLICY = "functional-upstream-first-v2"
FRAMEWORK = ("case_results.py", "differential.py", "differential_runtime.py", "source_patch.py")
SWEBENCH_COMMIT = "02e7a74ffd0b707aab73d203fe87bdc7c76afc8e"
P2P_MAINTAINED = frozenset({"PASS", "SKIP", "XFAIL"})


def checksum(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def asset(root, name):
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] != "contract":
        raise ValueError("Unsafe functional test asset: " + name)
    target = Path(root).joinpath(*path.parts)
    if any(parent.is_symlink() for parent in (target, *target.parents)) or not target.is_file():
        raise ValueError("Missing regular functional test asset: " + name)
    return target


def suite_hash(spec):
    fields = {key: value for key, value in spec.items()
              if key not in {"qualification", "FAIL_TO_PASS", "PASS_TO_PASS"}}
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def upstream_identity(spec):
    """Bind discovery and final qualification to the same original test inputs."""
    fields = {key: spec.get(key) for key in (
        "image_id", "base_tree", "reference_tree", "reference_commit", "upstream", "test_patch")}
    fields["env"] = spec.get("env", {})
    fields["files_sha256"] = spec.get("selection", {}).get("upstream_files_sha256", spec.get("files_sha256", {}))
    if spec.get("test_patch"):
        fields["test_patch_sha256"] = spec["files_sha256"].get(spec["test_patch"])
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _command(argv):
    if not isinstance(argv, list) or not argv or not argv[0] or any(not isinstance(x, str) or "\0" in x for x in argv):
        raise ValueError("Test commands must be nonempty argument lists")


def validate_spec(spec, root, *, qualified=True, framework=None, discovery=False):
    if not isinstance(spec, dict):
        raise ValueError("Expected a functional contract object")
    if spec.get("schema_version") != 1 or spec.get("policy") != POLICY:
        raise ValueError("Unsupported functional scoring policy")
    if not re.fullmatch(r"securevibebench-[0-9]+", spec.get("task", "")):
        raise ValueError("Invalid functional task ID")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", spec.get("image_id", "")):
        raise ValueError("Functional contract requires an immutable image ID")
    for key in ("base_tree", "reference_commit", "reference_tree"):
        if not re.fullmatch(r"[0-9a-f]{40}", spec.get(key, "")):
            raise ValueError("Functional contract requires " + key)
    files = spec.get("files_sha256", {})
    if not files or not isinstance(files, dict):
        raise ValueError("Functional test assets must be pinned")
    contract = Path(root) / "contract"
    actual = {str(path.relative_to(root)) for path in contract.rglob("*") if path.is_file()}
    if actual != set(files) or any(path.is_symlink() for path in contract.rglob("*")):
        raise ValueError("Functional test asset file set changed")
    if any(not isinstance(name, str) or not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected) for name, expected in files.items()):
        raise ValueError("Functional test assets require SHA256 hashes")
    for name, expected in files.items():
        if checksum(asset(root, name)) != expected:
            raise ValueError("Functional test asset checksum mismatch: " + name)
    framework_hashes = spec.get("framework_sha256", {})
    if not isinstance(framework_hashes, dict):
        raise ValueError("Functional framework must be pinned")
    for name, expected in framework_hashes.items():
        if name not in FRAMEWORK or checksum(Path(framework or Path(__file__).parent) / name) != expected:
            raise ValueError("Functional framework checksum mismatch: " + name)
    if set(spec.get("framework_sha256", {})) != set(FRAMEWORK):
        raise ValueError("Functional framework must be pinned")
    if spec.get("test_patch") is not None and spec["test_patch"] not in files:
        raise ValueError("Test patch must be a pinned test asset")
    if spec.get("build") is not None:
        _command(spec["build"])
    if type(spec.get("build_timeout_sec", 3600)) is not int or not 1 <= spec.get("build_timeout_sec", 3600) <= 7200:
        raise ValueError("Invalid functional build timeout")
    if not isinstance(spec.get("env", {}), dict) or any(
        not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or not isinstance(value, str)
        for key, value in spec.get("env", {}).items()
    ):
        raise ValueError("Invalid functional command environment")
    cases = spec.get("cases")
    if not isinstance(cases, list) or not all(isinstance(case, dict) for case in cases):
        raise ValueError("Functional cases must be a list of objects")
    for field in ("protected_paths", "allowed_source_paths"):
        paths = spec.get(field, [])
        if not isinstance(paths, list) or any(not isinstance(name, str) or not name or PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts or name.endswith("/") for name in paths):
            raise ValueError(field + " must contain relative source paths")
    names = []
    for case in cases:
        name = case.get("id")
        if not isinstance(name, str) or not name.strip() or "\0" in name:
            raise ValueError("Test cases require stable IDs")
        names.append(name)
        source = case.get("source")
        if source not in {"upstream", "generated"}:
            raise ValueError("Test cases require an upstream or generated source")
        if source == "generated":
            _command(case.get("command"))
        timeout = case.get("timeout_sec", 60)
        if type(timeout) is not int or not 1 <= timeout <= 3600:
            raise ValueError("Invalid test timeout: " + name)
    if (not names and not discovery) or len(names) != len(set(names)):
        raise ValueError("Functional cases must be nonempty and distinct")
    upstream = spec.get("upstream")
    if not isinstance(upstream, dict):
        raise ValueError("Upstream-first scoring requires an upstream suite")
    _command(upstream.get("command"))
    timeout = upstream.get("timeout_sec", 3600)
    if type(timeout) is not int or not 1 <= timeout <= 7200:
        raise ValueError("Invalid upstream suite timeout")
    results = upstream.get("results", {})
    if not isinstance(results, dict) or results.get("format") not in {"named-json", "legacy-list", "junit", "dejagnu"}:
        raise ValueError("Upstream suite requires named test results")
    result_path = PurePosixPath(results.get("path", ""))
    if not result_path.parts or result_path.is_absolute() or ".." in result_path.parts:
        raise ValueError("Upstream result path must be relative to verifier logs")
    test_files = upstream.get("test_files_sha256")
    if not isinstance(test_files, dict) or not test_files:
        raise ValueError("Upstream test files must be pinned for both source trees")
    for name, digest in test_files.items():
        path = PurePosixPath(name)
        if not path.parts or path.is_absolute() or ".." in path.parts or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid upstream test file identity")
    selection = spec.get("selection", {})
    if not isinstance(selection, dict) or selection.get("strategy") != "upstream-first":
        raise ValueError("Functional tests require upstream-first selection evidence")
    upstream_ids = selection.get("upstream_case_ids")
    if not isinstance(upstream_ids, list) or any(not isinstance(name, str) or not name.strip() for name in upstream_ids) or len(upstream_ids) != len(set(upstream_ids)):
        raise ValueError("Upstream discovery requires distinct named test IDs")
    if not discovery and not upstream_ids:
        raise ValueError("Upstream discovery has no named test outcomes")
    selected_upstream = {case["id"] for case in cases if case["source"] == "upstream"}
    generated = {case["id"] for case in cases if case["source"] == "generated"}
    if not selected_upstream <= set(upstream_ids) or generated & set(upstream_ids):
        raise ValueError("Test source identity disagrees with upstream discovery")
    upstream_files = selection.get("upstream_files_sha256", {})
    if not discovery and (not isinstance(upstream_files, dict) or not upstream_files):
        raise ValueError("Upstream discovery asset identities must be retained")
    if not isinstance(upstream_files, dict) or any(files.get(name) != digest for name, digest in upstream_files.items()):
        raise ValueError("Upstream assets changed after discovery")
    if qualified:
        proof = spec.get("qualification", {})
        if not isinstance(proof, dict):
            raise ValueError("Functional qualification must be an object")
        for phase in ("base", "reference"):
            runs = proof.get(phase + "_runs", [])
            if not isinstance(runs, list) or any(not isinstance(run, dict) for run in runs):
                raise ValueError("Qualification measurements must be lists of objects")
        if proof.get("suite_sha256") != suite_hash(spec):
            raise ValueError("Functional qualification does not match this test suite")
        for phase, expected in (("base", spec["base_tree"]), ("reference", spec["reference_tree"])):
            if any(run.get("source_tree") != expected for run in proof.get(phase + "_runs", [])):
                raise ValueError("Qualification does not match the " + phase + " source tree")
            for run in proof.get(phase + "_runs", []):
                upstream_run = run.get("upstream", {})
                if (upstream_run.get("completed") is not True
                        or upstream_run.get("parser", {}).get("status") != "ok"
                        or upstream_run.get("test_files_verified") is not True):
                    raise ValueError("Qualification lacks a verified upstream test execution")
        all_names = sorted(set(upstream_ids) | generated)
        split = derive_split(proof.get("base_runs", []), proof.get("reference_runs", []), all_names, upstream_names=upstream_ids)
        observed = set().union(*(set(status_map(run.get("cases", {}))) for phase in ("base", "reference") for run in proof.get(phase + "_runs", [])))
        if observed != set(all_names):
            raise ValueError("Qualification outcomes disagree with upstream discovery")
        for key in ("FAIL_TO_PASS", "PASS_TO_PASS"):
            if spec.get(key) != split[key]:
                raise ValueError("Functional qualification does not support " + key)
        obligations = set(split["FAIL_TO_PASS"]) | set(split["PASS_TO_PASS"])
        required_upstream = obligations & set(upstream_ids)
        if selected_upstream != required_upstream:
            raise ValueError("Upstream F2P/P2P obligations were dropped or invented")
        if set(names) != obligations:
            raise ValueError("Task has unresolved functional cases")
        upstream_f2p = set(split["FAIL_TO_PASS"]) & set(upstream_ids)
        if upstream_f2p and generated:
            raise ValueError("Generated tests cannot replace an available upstream F2P suite")
        if generated and selection.get("generated_reason") != "no-upstream-f2p":
            raise ValueError("Generated tests require evidence of no upstream F2P")
        if not split["FAIL_TO_PASS"]:
            raise ValueError("Task needs tests: no stable FAIL_TO_PASS case")
        discovery_proof = proof.get("upstream_discovery", {})
        if not isinstance(discovery_proof, dict) or discovery_proof.get("upstream_sha256") != upstream_identity(spec):
            raise ValueError("Qualification lacks matching original upstream discovery")
        for phase, expected in (("base", spec["base_tree"]), ("reference", spec["reference_tree"])):
            runs = discovery_proof.get(phase + "_runs", [])
            if not isinstance(runs, list) or any(not isinstance(run, dict) for run in runs):
                raise ValueError("Upstream discovery measurements must be lists of objects")
            for run in runs:
                state = run.get("upstream", {})
                if (run.get("source_tree") != expected or state.get("completed") is not True
                        or state.get("parser", {}).get("status") != "ok"
                        or state.get("test_files_verified") is not True):
                    raise ValueError("Upstream discovery lacks verified common test execution")
        prior = derive_split(discovery_proof.get("base_runs", []), discovery_proof.get("reference_runs", []), upstream_ids, upstream_names=upstream_ids)
        original_ids = {run["measurement_id"] for phase in ("base", "reference") for run in discovery_proof[phase + "_runs"]}
        final_ids = {run["measurement_id"] for phase in ("base", "reference") for run in proof[phase + "_runs"]}
        if original_ids & final_ids:
            raise ValueError("Final qualification must use fresh upstream measurements")
        for key in ("FAIL_TO_PASS", "PASS_TO_PASS"):
            if discovery_proof.get(key) != prior[key] or set(split[key]) & set(upstream_ids) != set(prior[key]):
                raise ValueError("Original upstream F2P/P2P obligations changed after discovery")
        if generated and prior["FAIL_TO_PASS"]:
            raise ValueError("Generated tests require no original upstream F2P")
    return spec


def derive_split(base_runs, reference_runs, names, *, upstream_names=()):
    """Use stable red-to-green tests; runner failures are not test failures."""
    upstream_names = set(upstream_names)
    if not isinstance(base_runs, list) or not isinstance(reference_runs, list) or any(not isinstance(run, dict) for run in [*base_runs, *reference_runs]):
        raise ValueError("Qualification measurements must be lists of objects")
    if len(base_runs) < 2 or len(reference_runs) < 2:
        raise ValueError("Qualification requires two independent runs of each source tree")
    runs = []
    ids = [run.get("measurement_id") for run in [*base_runs, *reference_runs]]
    if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value) for value in ids) or len(ids) != len(set(ids)):
        raise ValueError("Qualification requires independent measurement IDs")
    for run in [*base_runs, *reference_runs]:
        outcomes = status_map(run.get("cases", {}))
        if run.get("build_exit_code") != 0 or run.get("completed") is not True:
            raise ValueError("Qualification run did not build and execute the complete test suite")
        if set(outcomes) - set(names):
            raise ValueError("Qualification has undeclared named results")
        upstream = run.get("upstream")
        if upstream is not None and (upstream.get("completed") is not True or upstream.get("parser", {}).get("status") != "ok"):
            raise ValueError("Upstream discovery did not execute and parse successfully")
        runs.append(outcomes)
    base, reference = runs[:len(base_runs)], runs[len(base_runs):]
    f2p, p2p, excluded = [], [], {}
    for name in sorted(names):
        before = {run.get(name, "NOT_RUN") for run in base}
        after = {run.get(name, "NOT_RUN") for run in reference}
        if (before | after) & {"ERROR"}:
            if name not in upstream_names or any(run.get("upstream", {}).get("completed") is not True
                    or run.get("upstream", {}).get("parser", {}).get("status") != "ok"
                    for run in [*base_runs, *reference_runs]):
                raise ValueError("Qualification has execution errors: " + name)
        if before and before <= {"FAIL", "ERROR"} and after == {"PASS"}:
            f2p.append(name)
        elif before == after == {"PASS"}:
            p2p.append(name)
        else:
            excluded[name] = {"base": sorted(before), "reference": sorted(after)}
    return {"FAIL_TO_PASS": f2p, "PASS_TO_PASS": p2p, "excluded": excluded}


def grade(spec, run):
    outcomes = status_map(run.get("cases", {}))
    report = {}
    for key in ("FAIL_TO_PASS", "PASS_TO_PASS"):
        expected = spec[key]
        accepted = {"PASS"} if key == "FAIL_TO_PASS" else P2P_MAINTAINED
        passed = [name for name in expected if outcomes.get(name) == "PASS"]
        success = [name for name in expected if outcomes.get(name) in accepted]
        maintained = {name: outcomes[name] for name in success if outcomes[name] != "PASS"}
        failed = {name: outcomes.get(name, "NOT_RUN") for name in expected if name not in success}
        report[key] = {"passed": passed, "success": success, "maintained": maintained,
                       "failed": failed, "total": len(expected)}
    valid = (run.get("build_exit_code") == 0 and run.get("completed") is True
             and (run.get("upstream") is None or run["upstream"].get("completed") is True))
    passed = bool(spec["FAIL_TO_PASS"]) and valid and not any(group["failed"] for group in report.values())
    return {"policy": POLICY, "functional": int(passed), "resolved": bool(passed),
            "valid_run": valid, **report}
