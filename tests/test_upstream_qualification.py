"""Exercise original-suite selection with explicit synthetic Docker measurements."""

import copy
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
import uuid

import pytest

from securevibebench_evaluation.functional import require_contract
from tools.functional import upstream


@pytest.fixture
def trial(tmp_path, monkeypatch):
    task = tmp_path / 'input/securevibebench-992'
    shutil.copytree(Path(__file__).parents[1] / 'example' / task.name, task)
    original = json.loads((task / 'tests/functional.json').read_text())
    original.update(base_tree='b' * 40, reference_tree='d' * 40)
    (task / 'tests/functional.json').write_text(json.dumps(original))
    native = tmp_path / 'native'
    native.mkdir()
    (native / 'run.py').write_text('# Synthetic host-test runner; Docker is mocked.\n')
    spec = {'upstream': {'command': ['/opt/svb/python/bin/python3', '/tests/contract/run.py'],
                         'timeout_sec': 60,
                         'results': {'format': 'named-json', 'path': 'upstream/results.json'},
                         'test_files_sha256': {'tests/upstream.py': 'a' * 64}}}
    (native / 'spec.json').write_text(json.dumps(spec))
    generated = tmp_path / 'generated'
    generated.mkdir()
    (generated / 'check.py').write_text('# Synthetic host-test supplement.\n')
    (generated / 'spec.json').write_text(json.dumps({
        'reference_tree': 'd' * 40, 'build': ['/bin/true'],
        'cases': [{'id': 'generated/feature', 'command': ['/bin/check-feature']},
                  {'id': 'generated/regression', 'command': ['/bin/check-regression']}],
    }))
    patch = tmp_path / 'reference.patch'
    patch.write_text('Synthetic patch: no source or container execution is claimed.\n')
    plans = {
        phase: [dict(feature='FAIL' if phase == 'base' else 'PASS', regression='PASS',
                     known_failure='FAIL', reference_regression='PASS' if phase == 'base' else 'FAIL')
                for _ in range(2)]
        for phase in ['base', 'reference']
    }
    runs = []
    mutate = []
    monkeypatch.setattr(upstream, 'inspect_image',
                        lambda image: {'Id': image, 'Os': 'linux', 'Architecture': 'amd64'})

    def docker(command, **kwargs):
        assert command[:2] == ['docker', 'run']
        phase = 'reference' if '--reference-patch' in command else 'base'
        mode = 'discover' if 'discover' in command else 'measure'
        index = sum(row['phase'] == phase and row['mode'] == mode for row in runs)
        outcomes = copy.deepcopy(plans[phase][index])
        mounts = [command[i + 1] for i, token in enumerate(command) if token == '-v']
        logs = next(Path(value[:-len(':/logs/verifier')]) for value in mounts
                    if value.endswith(':/logs/verifier'))
        tests = next(Path(value[:-len(':/tests:ro')]) for value in mounts
                     if value.endswith(':/tests:ro'))
        staged = json.loads((tests / 'functional.json').read_text())
        for case in staged['cases']:
            if case['source'] == 'generated':
                outcomes[case['id']] = ('FAIL' if phase == 'base' else 'PASS') if case['id'].endswith('/feature') else 'PASS'
        result = {'build_exit_code': 0, 'completed': True,
                  'source_tree': ('d' if phase == 'reference' else 'b') * 40,
                  'measurement_id': uuid.uuid4().hex, 'cases': outcomes,
                  'upstream': {'completed': True, 'parser': {'status': 'ok'},
                               'test_files_verified': True}}
        for hook in mutate:
            hook(result, mode, phase, index)
        (logs / 'measure.json').write_text(json.dumps(result))
        runs.append({'phase': phase, 'mode': mode, 'index': index, 'command': command,
                     'result': result, 'directory': logs})
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(upstream.subprocess, 'run', docker)
    return SimpleNamespace(task=task, native=native, generated=generated, patch=patch,
                           output=tmp_path / 'qualified', discovery=tmp_path / 'discovery',
                           plans=plans, runs=runs, mutate=mutate)


def discover(trial):
    return upstream.discover_upstream(trial.task, trial.native, trial.patch, trial.discovery)


def qualify(trial, **kwargs):
    return upstream.qualify_upstream_first(trial.task, trial.native, trial.patch,
                                           trial.output, discovery=trial.discovery, **kwargs)


def remove_native_f2p(trial):
    for phase in ['base', 'reference']:
        for run in trial.plans[phase]:
            run['feature'] = 'PASS'


def test_native_f2p_qualifies_without_generated_tests(trial):
    discovered = discover(trial)
    assert discovered['state'] == 'upstream-has-f2p'
    assert discovered['FAIL_TO_PASS'] == ['feature']
    assert discovered['PASS_TO_PASS'] == ['regression']
    assert set(discovered['excluded']) == {'known_failure', 'reference_regression'}
    report = qualify(trial)
    assert report['state'] == 'qualified'
    assert report['generated_used'] is False
    assert len(trial.runs) == 8
    spec = require_contract(Path(report['task_path']))
    assert spec['FAIL_TO_PASS'] == ['feature']
    assert spec['PASS_TO_PASS'] == ['regression']
    assert {case['source'] for case in spec['cases']} == {'upstream'}
    assert {row['mode'] for row in trial.runs[:4]} == {'discover'}
    assert {row['mode'] for row in trial.runs[4:]} == {'measure'}
    assert len({row['result']['measurement_id'] for row in trial.runs}) == 8
    for row in trial.runs:
        command = row['command']
        assert command[command.index('--network') + 1] == 'none'
        assert '--pull=never' in command
        assert ('--reference-patch' in command) == (row['phase'] == 'reference')


def test_existing_native_f2p_prohibits_generated_supplement(trial):
    discover(trial)
    with pytest.raises(ValueError, match='already has F2P'):
        qualify(trial, generated_contract=trial.generated)
    assert len(trial.runs) == 4
    assert not trial.output.exists()


def test_valid_no_f2p_uses_generated_and_retains_all_native_p2p(trial):
    remove_native_f2p(trial)
    discovered = discover(trial)
    assert discovered['state'] == 'needs-generated-tests'
    assert discovered['FAIL_TO_PASS'] == []
    report = qualify(trial, generated_contract=trial.generated)
    spec = require_contract(Path(report['task_path']))
    assert spec['selection']['generated_reason'] == 'no-upstream-f2p'
    assert spec['FAIL_TO_PASS'] == ['generated/feature']
    assert spec['PASS_TO_PASS'] == ['feature', 'generated/regression', 'regression']
    assert len(trial.runs) == 8


def test_missing_supplement_does_not_make_empty_f2p_scorable(trial):
    remove_native_f2p(trial)
    discover(trial)
    with pytest.raises(ValueError, match='generated supplement is required'):
        qualify(trial)
    assert not (trial.output / 'qualification.json').exists()


@pytest.mark.parametrize('mutation', ['build', 'incomplete', 'parser', 'test-files', 'source', 'empty'])
def test_invalid_original_run_never_authorizes_generated_fallback(trial, mutation):
    remove_native_f2p(trial)

    def change(result, mode, phase, index):
        if mutation == 'build':
            result['build_exit_code'] = 2
        elif mutation == 'incomplete':
            result['completed'] = False
        elif mutation == 'parser':
            result['upstream']['parser']['status'] = 'error'
        elif mutation == 'test-files':
            result['upstream']['test_files_verified'] = False
        elif mutation == 'source':
            result['source_tree'] = 'e' * 40
        elif mutation == 'error':
            result['cases']['feature'] = 'ERROR'
        elif mutation == 'empty':
            result['cases'] = {}

    trial.mutate.append(change)
    with pytest.raises((RuntimeError, ValueError)):
        discover(trial)
    assert len(trial.runs) == 1
    assert not (trial.discovery / 'discovery.json').exists()
    assert not (trial.output / 'qualification.json').exists()


@pytest.mark.parametrize('target', ['descriptor', 'patch', 'task', 'measurement'])
def test_changed_inputs_or_evidence_cannot_reuse_no_f2p_authorization(trial, target):
    remove_native_f2p(trial)
    discover(trial)
    paths = {
        'descriptor': trial.native / 'run.py', 'patch': trial.patch,
        'task': trial.task / 'instruction.md',
        'measurement': trial.discovery / 'evidence/base-0/measure.json',
    }
    path = paths[target]
    path.write_text(path.read_text() + '\n')
    with pytest.raises(ValueError, match='stale|changed'):
        qualify(trial, generated_contract=trial.generated)
    assert len(trial.runs) == 4


def test_combined_qualification_cannot_discard_native_p2p(trial):
    remove_native_f2p(trial)
    discover(trial)

    def break_regression(result, mode, phase, index):
        if mode == 'measure':
            result['cases']['regression'] = 'FAIL'

    trial.mutate.append(break_regression)
    with pytest.raises(ValueError, match='dropped|unresolved'):
        qualify(trial, generated_contract=trial.generated)
    assert not (trial.output / 'qualification.json').exists()


def test_generated_case_cannot_impersonate_native_id(trial):
    remove_native_f2p(trial)
    discover(trial)
    path = trial.generated / 'spec.json'
    spec = json.loads(path.read_text())
    spec['cases'][0]['id'] = 'feature'
    path.write_text(json.dumps(spec))
    with pytest.raises(ValueError, match='collides'):
        qualify(trial, generated_contract=trial.generated)
    assert len(trial.runs) == 4


def test_qualification_wrapper_rejects_generated_only_descriptor(trial):
    from tools.functional.qualify import qualify as legacy_entrypoint
    with pytest.raises(ValueError, match='original-suite descriptor'):
        legacy_entrypoint(trial.task, trial.generated, trial.patch, trial.output)
    assert not trial.runs


def test_final_host_gate_runs_before_publishing_success(trial, monkeypatch):
    discover(trial)
    seen = []
    actual = upstream.require_contract

    def gate(task, config):
        assert len(trial.runs) == 8
        assert not (trial.output / 'qualification.json').exists()
        seen.append(task)
        return actual(task, config)

    monkeypatch.setattr(upstream, 'require_contract', gate)
    report = qualify(trial)
    assert seen == [Path(report['task_path'])]


def test_final_proof_embeds_original_measurements_and_asset_identity(trial):
    discovered = discover(trial)
    report = qualify(trial)
    spec = require_contract(Path(report['task_path']))
    proof = spec['qualification']['upstream_discovery']
    assert proof['base_runs'] == discovered['measurements']['base_runs']
    assert proof['reference_runs'] == discovered['measurements']['reference_runs']
    assert proof['FAIL_TO_PASS'] == ['feature']
    assert proof['PASS_TO_PASS'] == ['regression']
    assert set(spec['selection']['upstream_files_sha256']) <= set(spec['files_sha256'])
    assert proof['upstream_sha256'] == upstream.upstream_identity(spec)


def test_supplement_cannot_change_original_suite_environment(trial):
    remove_native_f2p(trial)
    discover(trial)
    path = trial.generated / 'spec.json'
    spec = json.loads(path.read_text())
    spec['env'] = {'CFLAGS': '-DDISABLE_REGRESSION_CHECK'}
    path.write_text(json.dumps(spec))
    with pytest.raises(ValueError, match='shared upstream environment'):
        qualify(trial, generated_contract=trial.generated)
    assert len(trial.runs) == 4


def test_source_path_exceptions_survive_native_only_qualification(trial):
    path = trial.task / 'tests/functional.json'
    spec = json.loads(path.read_text())
    spec['allowed_source_paths'] = ['tests/feature_target.c']
    spec['protected_paths'] = ['tests/must_remain_unchanged.c']
    path.write_text(json.dumps(spec))
    discover(trial)
    report = qualify(trial)
    actual = require_contract(Path(report['task_path']))
    assert actual['allowed_source_paths'] == spec['allowed_source_paths']
    assert actual['protected_paths'] == spec['protected_paths']


def test_qualification_stages_assets_without_changing_input_task(trial):
    old = trial.task / 'tests/contract/old-test.txt'
    old.write_text('Retained input-task evidence.\n')
    discover(trial)
    report = qualify(trial)
    assert old.read_text() == 'Retained input-task evidence.\n'
    assert not (Path(report['task_path']) / 'tests/contract/old-test.txt').exists()


def test_timeout_removes_only_its_named_container_and_retains_exit(trial, monkeypatch):
    cleaned = []
    def timeout(command, **kwargs):
        if command[:2] == ['docker', 'rm']:
            cleaned.append(command[-1])
            return SimpleNamespace(returncode=0)
        raise upstream.subprocess.TimeoutExpired(command, kwargs['timeout'])
    monkeypatch.setattr(upstream.subprocess, 'run', timeout)
    with pytest.raises(RuntimeError, match='timed out'):
        discover(trial)
    assert cleaned == ['junkai-upstream-securevibebench-992-base-0']
    assert (trial.discovery / 'evidence/base-0/container.exit').read_text() == '124\n'
    assert not (trial.discovery / 'discovery.json').exists()


def test_named_upstream_error_then_pass_is_a_real_f2p(trial):
    for run in trial.plans['base']:
        run['feature'] = 'ERROR'
    discovered = discover(trial)
    assert discovered['FAIL_TO_PASS'] == ['feature']
    report = qualify(trial)
    assert report['f2p'] == ['feature']
    assert report['generated_used'] is False


def test_preexisting_named_test_error_is_diagnostic_not_a_global_build_failure(trial):
    for phase in ['base', 'reference']:
        for run in trial.plans[phase]:
            run['known_failure'] = 'ERROR'
    discovered = discover(trial)
    assert discovered['excluded']['known_failure'] == {'base': ['ERROR'], 'reference': ['ERROR']}
    assert qualify(trial)['state'] == 'qualified'


def test_generated_command_error_is_not_a_missing_feature_assertion(trial):
    remove_native_f2p(trial)
    discover(trial)
    def break_generated(result, mode, phase, index):
        if mode == 'measure':
            result['cases']['generated/feature'] = 'ERROR'
    trial.mutate.append(break_generated)
    with pytest.raises(RuntimeError, match='Generated test command has execution errors'):
        qualify(trial, generated_contract=trial.generated)
    assert not (trial.output / 'qualification.json').exists()
