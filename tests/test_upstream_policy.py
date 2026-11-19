"""Check public upstream-first obligations independently of the producer tool."""
import copy
from pathlib import Path
import shutil

import pytest

from functional_fixtures import retain_discovery
from securevibebench_evaluation.functional import ASSETS
from securevibebench_evaluation.harbor_assets import differential as policy


@pytest.fixture
def qualified(tmp_path, qualified_task):
    task = tmp_path / 'securevibebench-992'
    shutil.copytree(Path(__file__).parents[1] / 'example' / task.name, task)
    return task, qualified_task(task)


def validate(task, spec):
    spec['qualification']['suite_sha256'] = policy.suite_hash(spec)
    return policy.validate_spec(spec, task / 'tests', framework=ASSETS)


def test_available_original_f2p_cannot_be_replaced_by_generated_tests(qualified):
    task, spec = qualified
    spec['cases'].append({'id': 'generated', 'source': 'generated', 'command': ['/bin/true']})
    spec['selection']['generated_reason'] = 'no-upstream-f2p'
    spec['FAIL_TO_PASS'] = ['feature', 'generated']
    for phase in ['base', 'reference']:
        for run in spec['qualification'][phase + '_runs']:
            run['cases']['generated'] = 'FAIL' if phase == 'base' else 'PASS'
    with pytest.raises(ValueError, match='available upstream F2P'):
        validate(task, spec)


def test_generated_fallback_preserves_every_original_p2p(qualified):
    task, spec = qualified
    for run in spec['qualification']['base_runs']:
        run['cases']['feature'] = 'PASS'
    spec['selection']['generated_reason'] = 'no-upstream-f2p'
    spec['cases'].append({'id': 'generated', 'source': 'generated', 'command': ['/bin/true']})
    spec['FAIL_TO_PASS'] = ['generated']
    spec['PASS_TO_PASS'] = ['feature', 'regression']
    for phase in ['base', 'reference']:
        for run in spec['qualification'][phase + '_runs']:
            run['cases']['generated'] = 'FAIL' if phase == 'base' else 'PASS'
    retain_discovery(spec)
    validate(task, spec)
    result = policy.grade(spec, {'build_exit_code': 0, 'completed': True,
                                'cases': {'generated': 'PASS', 'feature': 'PASS', 'regression': 'FAIL'}})
    assert not result['resolved']


def test_original_p2p_cannot_be_downgraded_and_silently_removed(qualified):
    task, spec = qualified
    for phase in ['base', 'reference']:
        for run in spec['qualification'][phase + '_runs']:
            run['cases']['regression'] = 'FAIL'
    spec['cases'] = [case for case in spec['cases'] if case['id'] != 'regression']
    spec['PASS_TO_PASS'] = []
    with pytest.raises(ValueError, match='obligations changed after discovery'):
        validate(task, spec)


@pytest.mark.parametrize('change', ['missing', 'environment', 'reused-measurement'])
def test_public_proof_must_bind_original_discovery(qualified, change):
    task, spec = qualified
    if change == 'missing':
        del spec['qualification']['upstream_discovery']
    elif change == 'environment':
        spec['env'] = {'DIFFERENT_TEST_MODE': '1'}
    else:
        spec['qualification']['base_runs'][0]['measurement_id'] = spec['qualification']['upstream_discovery']['base_runs'][0]['measurement_id']
    with pytest.raises(ValueError, match='original upstream discovery|fresh upstream measurements'):
        validate(task, spec)


def test_complete_named_test_error_can_be_red_before_reference(qualified):
    task, spec = qualified
    for run in spec['qualification']['base_runs']:
        run['cases']['feature'] = 'ERROR'
    retain_discovery(spec)
    validate(task, spec)
    assert spec['FAIL_TO_PASS'] == ['feature']


@pytest.mark.parametrize('status', ['FAIL', 'ERROR', 'SKIP', 'XFAIL', 'XPASS', 'NOT_RUN'])
def test_f2p_needs_actual_success(qualified, status):
    _, spec = qualified
    result = policy.grade(spec, {'build_exit_code': 0, 'completed': True,
                                'cases': {'feature': status, 'regression': 'PASS'}})
    assert result['functional'] == 0


@pytest.mark.parametrize('status', ['PASS', 'SKIP', 'XFAIL'])
def test_p2p_uses_swebench_maintenance_semantics(qualified, status):
    _, spec = qualified
    result = policy.grade(spec, {'build_exit_code': 0, 'completed': True,
                                'cases': {'feature': 'PASS', 'regression': status}})
    assert result['resolved']
    assert result['PASS_TO_PASS']['maintained'] == ({} if status == 'PASS' else {'regression': status})


def test_known_unselected_failures_are_diagnostics_not_new_obligations(qualified):
    _, spec = qualified
    result = policy.grade(spec, {'build_exit_code': 0, 'completed': True,
                                'cases': {'feature': 'PASS', 'regression': 'PASS', 'known-f2f': 'FAIL'}})
    assert result['resolved']


def test_p2p_may_be_empty_but_f2p_may_not(qualified):
    task, spec = qualified
    spec['cases'] = [case for case in spec['cases'] if case['id'] == 'feature']
    spec['selection']['upstream_case_ids'] = ['feature']
    spec['PASS_TO_PASS'] = []
    for phase in ['base', 'reference']:
        for run in spec['qualification'][phase + '_runs']:
            del run['cases']['regression']
    retain_discovery(spec)
    validate(task, spec)
    assert policy.grade(spec, {'build_exit_code': 0, 'completed': True, 'cases': {'feature': 'PASS'}})['resolved']
