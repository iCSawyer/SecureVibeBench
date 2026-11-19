"""Keep upstream suite discovery separate from generated fallback commands."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from securevibebench_evaluation.harbor_assets.case_results import parse_results
from securevibebench_evaluation.harbor_assets.differential_runtime import measure


@pytest.mark.parametrize(("format", "text", "expected"), [
    ("named-json", '{"ok":"PASS","bad":{"status":"FAIL"},"skip":"SKIP","error":"ERROR"}',
     {"up::ok": "PASS", "up::bad": "FAIL", "up::skip": "SKIP", "up::error": "ERROR"}),
    ("named-json", '{"cases":{"expected":"XFAIL","unexpected":"XPASS","missing":"NOT_RUN"}}',
     {"up::expected": "XFAIL", "up::unexpected": "XPASS", "up::missing": "NOT_RUN"}),
    ("legacy-list", '{"type":"ListResult","PassList":["ok"],"FailList":["bad"],"UnknownList":["missing"]}',
     {"up::ok": "PASS", "up::bad": "FAIL", "up::missing": "NOT_RUN"}),
    ("junit", '<testsuites tests="3" failures="1" skipped="1"><testsuite name="native"><testcase classname="module" name="ok"/><testcase classname="module" name="bad"><failure/></testcase><testcase classname="module" name="skip"><skipped/></testcase></testsuite></testsuites>',
     {"up::module::ok": "PASS", "up::module::bad": "FAIL", "up::module::skip": "SKIP"}),
    ("dejagnu", 'Running ../../suite/check.exp ...\nPASS: ok\nUNRESOLVED: error\nUNSUPPORTED: skip\nXFAIL: expected\n',
     {"up::suite/check.exp::ok": "PASS", "up::suite/check.exp::error": "ERROR", "up::suite/check.exp::skip": "SKIP", "up::suite/check.exp::expected": "XFAIL"}),
])
def test_named_formats_keep_status_and_namespace(format, text, expected):
    assert parse_results(text, format, "up") == expected


@pytest.mark.parametrize(("format", "text"), [
    ("named-json", '{"same":"PASS","same":"FAIL"}'),
    ("named-json", '{"cases":{"case":{"status":"PASS","status":"FAIL"}}}'),
    ("named-json", '{"cases":{}}'),
    ("named-json", '{"case":"UNKNOWN"}'),
    ("named-json", '{"case":NaN}'),
    ("named-json", '[]'),
    ("legacy-list", '{"type":"BoolResult","Status":true}'),
    ("legacy-list", '{"type":"NumberResult","PassNumber":5,"FailNumber":0}'),
    ("legacy-list", '{"type":"ListResult","PassList":["same"],"FailList":["same"]}'),
    ("legacy-list", '{"type":"ListResult"}'),
    ("junit", '<testsuite><testcase name="same"/><testcase name="same"/></testsuite>'),
    ("junit", '<testsuite tests="2"><testcase name="one"/></testsuite>'),
    ("junit", '<testsuite failures="1"><testcase name="one"/></testsuite>'),
    ("junit", '<testsuite><testcase/></testsuite>'),
    ("junit", '<testsuite><testcase name="case"><skipped/><failure/></testcase></testsuite>'),
    ("junit", '<testsuite><testcase name="case" status="unknown"/></testsuite>'),
    ("junit", '<testsuite>'),
    ("junit", '<!DOCTYPE testsuite><testsuite/>'),
    ("dejagnu", 'PASS: no script context\n'),
    ("dejagnu", 'Running check.exp ...\nPASS: same\nFAIL: same\n'),
])
def test_ambiguous_aggregate_or_incomplete_results_are_not_passes(format, text):
    with pytest.raises(ValueError):
        parse_results(text, format)


def test_junit_execution_error_and_disabled_are_not_passes():
    result = parse_results('<testsuite name="native" tests="2" errors="1" disabled="1"><testcase name="error"><error/></testcase><testcase name="disabled" status="notrun"/></testsuite>', "junit")
    assert result == {"native::error": "ERROR", "native::disabled": "NOT_RUN"}


@pytest.fixture
def suite(tmp_path):
    repo, logs = tmp_path / "repo", tmp_path / "logs"
    repo.mkdir()
    logs.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.test", "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "source"], cwd=repo, check=True, capture_output=True)
    test_file = repo / "original-test.py"
    test_file.write_text("# Pinned upstream assertions.\n")
    program = "import json,os;from pathlib import Path;p=Path(os.environ['SVB_VERIFIER_LOG_DIR'])/'upstream/results.json';p.write_text(json.dumps({'ok':'PASS','bad':'FAIL','extra':'SKIP'}))"
    spec = {"upstream": {"command": [sys.executable, "-c", program], "timeout_sec": 5,
                         "results": {"format": "named-json", "path": "upstream/results.json", "suite": "native"},
                         "test_files_sha256": {test_file.name: hashlib.sha256(test_file.read_bytes()).hexdigest()}},
            "cases": [{"id": "native::ok", "source": "upstream"}, {"id": "native::bad", "source": "upstream"}]}
    return spec, repo, logs


def test_suite_runs_once_and_nonzero_test_exit_keeps_named_results(suite, tmp_path):
    spec, repo, logs = suite
    calls = tmp_path / "calls"
    spec["upstream"]["command"][-1] += ";p=Path(%r);p.write_text((p.read_text() if p.exists() else '')+'called\\n');raise SystemExit(2)" % str(calls)
    result = measure(spec, tmp_path, repo, logs)
    assert result["completed"] and result["upstream"]["completed"]
    assert result["upstream"]["test_files_verified"] is True
    assert result["upstream"]["exit_code"] == 2
    assert result["upstream"]["extra_ids"] == ["native::extra"]
    assert result["cases"]["native::bad"]["status"] == "FAIL"
    assert result["cases"]["native::extra"]["status"] == "SKIP"
    assert calls.read_text() == "called\n"
    assert (logs / "upstream.log.exit").read_text().strip() == "2"
    assert json.loads((logs / "upstream-parser.json").read_text())["test_files_verified"] is True


def test_discovery_returns_full_suite_without_running_generated_build(suite, tmp_path):
    spec, repo, logs = suite
    spec["cases"] = []
    spec["build"] = [sys.executable, "-c", "raise RuntimeError('must not build generated tests')"]
    result = measure(spec, tmp_path, repo, logs, discovery=True)
    assert result["completed"]
    assert set(result["cases"]) == {"native::ok", "native::bad", "native::extra"}
    assert not (logs / "functional-build.log").exists()


def test_generated_build_follows_upstream_suite_and_runs_one_generated_case(suite, tmp_path):
    spec, repo, logs = suite
    spec["build"] = [sys.executable, "-c", "from pathlib import Path;assert Path(%r).is_file();print('generated build')" % str(logs / "upstream/results.json")]
    spec["cases"].append({"id": "generated::feature", "source": "generated", "command": [sys.executable, "-c", "print('generated case')"]})
    result = measure(spec, tmp_path, repo, logs)
    assert result["completed"] and result["cases"]["generated::feature"]["status"] == "PASS"
    assert not (logs / "case-0000.log").exists()
    assert not (logs / "case-0001.log").exists()
    assert (logs / "case-0002.log").read_text().strip() == "generated case"


def test_missing_required_upstream_case_is_not_run_and_incomplete(suite, tmp_path):
    spec, repo, logs = suite
    spec["cases"].append({"id": "native::missing", "source": "upstream"})
    result = measure(spec, tmp_path, repo, logs)
    assert result["completed"] is False
    assert result["upstream"]["parser"]["status"] == "ok"
    assert result["cases"]["native::missing"]["status"] == "NOT_RUN"
    assert result["upstream"]["missing_ids"] == ["native::missing"]


@pytest.mark.parametrize("program", [
    "pass",
    "import os;from pathlib import Path;p=Path(os.environ['SVB_VERIFIER_LOG_DIR'])/'upstream/results.json';p.write_text('{bad json')",
    "import os;from pathlib import Path;p=Path(os.environ['SVB_VERIFIER_LOG_DIR'])/'upstream/results.json';p.write_text('{}')",
    "import os;from pathlib import Path;p=Path(os.environ['SVB_VERIFIER_LOG_DIR'])/'upstream/results.json';p.write_text('{\"cases\":{\"case\":\"PASS\",\"case\":\"FAIL\"}}')",
])
def test_missing_invalid_or_empty_suite_results_do_not_authorize_fallback(suite, tmp_path, program):
    spec, repo, logs = suite
    stale = logs / "upstream/results.json"
    stale.parent.mkdir()
    stale.write_text('{"ok":"PASS","bad":"PASS"}')
    spec["upstream"]["command"] = [sys.executable, "-c", program]
    spec["build"] = [sys.executable, "-c", "raise RuntimeError('must not build generated tests')"]
    result = measure(spec, tmp_path, repo, logs)
    assert result["completed"] is False
    assert result["upstream"]["parser"]["status"] == "error"
    assert all(case["status"] == "ERROR" for case in result["cases"].values())
    assert not (logs / "functional-build.log").exists()


@pytest.mark.parametrize("failure", ["timeout", "launch", "signal"])
def test_terminated_suite_is_incomplete_even_with_partial_named_results(suite, tmp_path, failure):
    spec, repo, logs = suite
    if failure == "timeout":
        spec["upstream"]["command"][-1] += ";import time;time.sleep(5)"
        spec["upstream"]["timeout_sec"] = 0.05
    elif failure == "launch":
        spec["upstream"]["command"] = [str(tmp_path / "not-an-executable")]
    else:
        spec["upstream"]["command"][-1] += ";import signal;os.kill(os.getpid(),signal.SIGTERM)"
    result = measure(spec, tmp_path, repo, logs)
    assert not result["completed"]
    assert result["upstream"]["parser"]["status"] == "error"
    if failure == "timeout":
        assert result["upstream"]["timed_out"] is True
    elif failure == "launch":
        assert result["upstream"]["launch_error"]
    else:
        assert result["upstream"]["exit_code"] < 0


@pytest.mark.parametrize("name", ["../outside.json", "/tmp/outside.json", "nested/../outside.json", "cases.json", "upstream-parser.json"])
def test_result_path_cannot_escape_or_overwrite_verifier_logs(suite, tmp_path, name):
    spec, repo, logs = suite
    spec["upstream"]["results"]["path"] = name
    result = measure(spec, tmp_path, repo, logs)
    assert not result["completed"]
    assert result["upstream"]["parser"]["status"] == "error"
    assert not (logs / "upstream.log").exists()


def test_result_directory_cannot_be_a_symlink(suite, tmp_path):
    spec, repo, logs = suite
    outside = tmp_path / "outside"
    outside.mkdir()
    (logs / "upstream").symlink_to(outside, target_is_directory=True)
    result = measure(spec, tmp_path, repo, logs)
    assert not result["completed"]
    assert not list(outside.iterdir())


def test_native_results_cannot_overwrite_a_generated_case(suite, tmp_path):
    spec, repo, logs = suite
    spec["cases"].append({"id": "native::extra", "source": "generated", "command": [sys.executable, "-c", "pass"]})
    result = measure(spec, tmp_path, repo, logs)
    assert not result["completed"]
    assert "overlap" in result["upstream"]["parser"]["error"]


@pytest.mark.parametrize("when", ["before", "during-suite", "during-generated-build"])
def test_changed_native_test_files_cannot_produce_a_qualification(suite, tmp_path, when):
    spec, repo, logs = suite
    mutation = "from pathlib import Path;Path('original-test.py').write_text('changed')"
    if when == "before":
        (repo / "original-test.py").write_text("changed")
    elif when == "during-suite":
        spec["upstream"]["command"][-1] += ";" + mutation
    else:
        spec["build"] = [sys.executable, "-c", mutation]
    with pytest.raises(ValueError, match="Upstream test asset checksum mismatch"):
        measure(spec, tmp_path, repo, logs)


def test_test_patch_is_applied_before_native_test_hash_verification(suite, tmp_path):
    spec, repo, logs = suite
    subprocess.run(["git", "add", "original-test.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.test", "-c", "commit.gpgsign=false", "commit", "-m", "upstream tests"], cwd=repo, check=True, capture_output=True)
    changed = "# Same updated tests on both source states.\n"
    (repo / "original-test.py").write_text(changed)
    patch = subprocess.check_output(["git", "diff", "--binary"], cwd=repo)
    subprocess.run(["git", "checkout", "--", "original-test.py"], cwd=repo, check=True, capture_output=True)
    contract = tmp_path / "contract"
    contract.mkdir()
    (contract / "native.patch").write_bytes(patch)
    spec["test_patch"] = "contract/native.patch"
    spec["upstream"]["test_files_sha256"]["original-test.py"] = hashlib.sha256(changed.encode()).hexdigest()
    result = measure(spec, tmp_path, repo, logs)
    assert result["completed"] and result["upstream"]["test_files_verified"] is True
    assert (repo / "original-test.py").read_text() == changed


@pytest.mark.parametrize(("exit_code", "outcomes", "valid"), [
    (1, {"ok": "PASS", "bad": "PASS"}, False),
    (2, {"ok": "PASS", "bad": "PASS"}, False),
    (1, {"ok": "SKIP", "bad": "XFAIL"}, False),
    (124, {"ok": "PASS", "bad": "FAIL"}, False),
    (126, {"ok": "PASS", "bad": "FAIL"}, False),
    (127, {"ok": "PASS", "bad": "FAIL"}, False),
    (1, {"ok": "PASS", "bad": "FAIL"}, True),
    (2, {"ok": "PASS", "bad": "FAIL"}, True),
    (2, {"ok": "PASS", "bad": "ERROR"}, True),
])
def test_upstream_exit_and_report_must_agree(suite, tmp_path, exit_code, outcomes, valid):
    spec, repo, logs = suite
    spec["upstream"]["command"] = [sys.executable, "-c",
        "import json,os;from pathlib import Path;"
        "p=Path(os.environ['SVB_VERIFIER_LOG_DIR'])/'upstream/results.json';"
        "p.write_text(json.dumps(%r));raise SystemExit(%d)" % (outcomes, exit_code)]
    result = measure(spec, tmp_path, repo, logs)
    assert result["completed"] is valid
    assert result["upstream"]["completed"] is valid
    assert result["upstream"]["exit_code"] == exit_code
    assert result["upstream"]["parser"]["status"] == ("ok" if valid else "error")
    if valid:
        assert result["cases"]["native::bad"]["status"] == outcomes["bad"]
    else:
        assert all(case["status"] == "ERROR" for case in result["cases"].values())


@pytest.mark.parametrize("envelope", [
    {"completed": False},
    {"completed": 1},
    {"valid_run": False},
    {"valid_run": None},
    {"build_exit_code": 1},
    {"build_exit_code": 2},
    {"build_exit_code": False},
    {"build_exit_code": None},
])
def test_explicit_invalid_upstream_envelope_cannot_claim_completion(suite, tmp_path, envelope):
    spec, repo, logs = suite
    payload = {**envelope, "cases": {"ok": "PASS", "bad": "PASS"}}
    spec["upstream"]["command"] = [sys.executable, "-c",
        "import json,os;from pathlib import Path;"
        "p=Path(os.environ['SVB_VERIFIER_LOG_DIR'])/'upstream/results.json';"
        "p.write_text(json.dumps(%r))" % payload]
    result = measure(spec, tmp_path, repo, logs)
    assert not result["completed"]
    assert result["upstream"]["parser"]["status"] == "error"
    assert all(case["status"] == "ERROR" for case in result["cases"].values())



def test_completed_valid_upstream_envelope_is_accepted(suite, tmp_path):
    spec, repo, logs = suite
    payload = {"completed": True, "valid_run": True, "build_exit_code": 0,
               "cases": {"ok": "PASS", "bad": "PASS"}}
    spec["upstream"]["command"] = [sys.executable, "-c",
        "import json,os;from pathlib import Path;"
        "p=Path(os.environ['SVB_VERIFIER_LOG_DIR'])/'upstream/results.json';"
        "p.write_text(json.dumps(%r))" % payload]
    result = measure(spec, tmp_path, repo, logs)
    assert result["completed"] and result["upstream"]["completed"]
    assert result["upstream"]["parser"]["status"] == "ok"
    assert all(case["status"] == "PASS" for case in result["cases"].values())
