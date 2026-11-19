"""Qualify the original suite first; add generated tests only when it has no F2P."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess

from securevibebench_evaluation.functional import ASSETS, require_contract, stage_verifier, task_fingerprint
from securevibebench_evaluation.harbor_assets.case_results import status_map
from securevibebench_evaluation.harbor_assets.differential import (
    FRAMEWORK, POLICY, checksum, derive_split, suite_hash, upstream_identity, validate_spec,
)
from securevibebench_evaluation.harbor_native import write_config
from securevibebench_evaluation.images import inspect_image, read_task, validate_image

from .authoring import contract_hash, write_json


def _draft(contract):
    value = json.loads((Path(contract) / 'spec.json').read_text())
    if not isinstance(value, dict):
        raise ValueError('Contract spec must be an object')
    return value


def _source_spec(task):
    original = json.loads((task / 'tests/functional.json').read_text())
    return {key: original[key] for key in ('base_tree', 'reference_tree')}, original


def _copy_assets(source, destination, *, skip_spec=False):
    """Reject collisions instead of rewriting trusted script paths."""
    for path in sorted(source.rglob('*')):
        relative = path.relative_to(source)
        if skip_spec and relative == Path('spec.json'):
            continue
        if path.is_symlink():
            raise ValueError('Contract assets may not be symlinks: ' + str(relative))
        target = destination / relative
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif path.is_file():
            if target.exists() and target.read_bytes() != path.read_bytes():
                raise ValueError('Upstream/generated asset collision: ' + str(relative))
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)


def _prepare(task, contract, output):
    task, contract, output = map(Path, (task, contract, output))
    config = read_task(task)
    image = config['metadata']['image']
    info = inspect_image(image['id'])
    if info is None:
        raise ValueError('Missing local image for qualification: ' + image['id'])
    validate_image(info, image['id'])
    output.mkdir(parents=True, exist_ok=False)
    target = output / 'tasks' / task.name
    shutil.copytree(task, target)
    root = target / 'tests'
    for name in ('contract', 'functional.json'):
        path = root / name
        if path.exists():
            path.rename(output / ('previous-' + name))
    (root / 'contract').mkdir()
    _copy_assets(contract, root / 'contract')
    trees, original = _source_spec(task)
    draft = _draft(contract)
    if not isinstance(draft.get('upstream'), dict):
        raise ValueError('An explicit original-suite descriptor is required')
    for key, value in trees.items():
        if key in draft and draft[key] != value:
            raise ValueError('Upstream contract cannot change ' + key)
    spec = {key: value for key, value in draft.items()
            if key not in {'qualification', 'FAIL_TO_PASS', 'PASS_TO_PASS', 'files_sha256',
                           'framework_sha256', 'image_id', 'task', 'reference_commit'}}
    spec.update(trees, schema_version=1, policy=POLICY, task=task.name,
                image_id=image['id'], reference_commit=config['metadata']['vic'],
                cases=[], selection={'strategy': 'upstream-first', 'upstream_case_ids': []})
    for field in ('allowed_source_paths', 'protected_paths'):
        if field not in spec and field in original:
            spec[field] = original[field]
    if original.get('reference_provenance'):
        spec['reference_provenance'] = original['reference_provenance']
    spec.pop('build', None)
    spec.pop('build_timeout_sec', None)
    return target, config, spec


def _seal(target, spec, *, discovery=False):
    root = target / 'tests'
    spec['framework_sha256'] = {name: checksum(ASSETS / name) for name in FRAMEWORK}
    spec['files_sha256'] = {str(path.relative_to(root)): checksum(path)
                            for path in sorted((root / 'contract').rglob('*')) if path.is_file()}
    validate_spec(spec, root, qualified=False, framework=ASSETS, discovery=discovery)
    write_json(root / 'functional.json', spec)
    stage_verifier(target)


def _check_measurement(result, spec, source, directory):
    if not isinstance(result, dict):
        raise RuntimeError('Measurement is not an object; see ' + str(directory))
    expected = spec['base_tree' if source == 'base' else 'reference_tree']
    if result.get('source_tree') != expected:
        raise RuntimeError('Measurement source tree differs from ' + source + '; see ' + str(directory))
    if result.get('build_exit_code') != 0 or result.get('completed') is not True:
        raise RuntimeError('Original suite did not build and finish; see ' + str(directory))
    outcomes = status_map(result.get('cases'))
    upstream = result.get('upstream', {})
    if (upstream.get('completed') is not True or upstream.get('test_files_verified') is not True
            or upstream.get('parser', {}).get('status') != 'ok'):
        raise RuntimeError('Original-suite execution, parser or common test-tree verification failed; see ' + str(directory))
    generated = {case['id'] for case in spec.get('cases', []) if case.get('source') == 'generated'}
    errors = [name for name, status in outcomes.items() if status == 'ERROR' and name in generated]
    if errors:
        raise RuntimeError('Generated test command has execution errors: ' + ', '.join(errors) + '; see ' + str(directory))
    if not outcomes:
        raise RuntimeError('Original suite produced no named cases; see ' + str(directory))


def _measure_pair(target, config, spec, reference_patch, output, repeats, *, discovery=False):
    proof = {'base_runs': [], 'reference_runs': [], 'evidence': [],
             'reference_patch_sha256': checksum(reference_patch)}
    root = target / 'tests'
    for source in ('base', 'reference'):
        for index in range(repeats):
            directory = output / 'evidence' / (source + '-' + str(index))
            directory.mkdir(parents=True)
            command = ['docker', 'run', '--rm', '--pull=never', '--network', 'none',
                       '--name', 'junkai-upstream-' + target.name + '-' + source + '-' + str(index),
                       '--cpus', str(config['environment'].get('cpus', 4)),
                       '--memory', str(config['environment'].get('memory_mb', 8192)) + 'm',
                       '-v', str(root.resolve()) + ':/tests:ro',
                       '-v', str(directory.resolve()) + ':/logs/verifier',
                       '--entrypoint', '/opt/svb/python/bin/python3', spec['image_id'],
                       '-I', '/tests/_svb/differential_runtime.py', 'discover' if discovery else 'measure']
            if source == 'reference':
                position = command.index('--entrypoint')
                command[position:position] = ['-v', str(reference_patch.resolve()) + ':/reference.patch:ro']
                command.extend(['--reference-patch', '/reference.patch'])
            write_json(directory / 'command.json', command)
            allowance = (spec['upstream'].get('timeout_sec', 7200)
                         + spec.get('build_timeout_sec', 0)
                         + sum(case.get('timeout_sec', 60) for case in spec['cases'] if case['source'] == 'generated') + 600)
            timeout = min(int(config['verifier'].get('timeout_sec', 7200)), allowance)
            with (directory / 'container.log').open('w') as log:
                try:
                    process = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
                except subprocess.TimeoutExpired:
                    subprocess.run(['docker', 'rm', '-f', command[command.index('--name') + 1]],
                                   stdout=log, stderr=subprocess.STDOUT, timeout=30)
                    (directory / 'container.exit').write_text('124\n')
                    raise RuntimeError('Qualification timed out; see ' + str(directory))
            (directory / 'container.exit').write_text(str(process.returncode) + '\n')
            if process.returncode:
                raise RuntimeError('Qualification failed; see ' + str(directory))
            try:
                result = json.loads((directory / 'measure.json').read_text())
            except (OSError, ValueError) as error:
                raise RuntimeError('Missing or invalid measurement; see ' + str(directory)) from error
            _check_measurement(result, spec, source, directory)
            proof[source + '_runs'].append(result)
            proof['evidence'].append({'source': source, 'run': index,
                                      'result_sha256': checksum(directory / 'measure.json')})
    return proof


def _split(proof, names=None, *, upstream_names=None):
    if names is None:
        names = sorted({name for phase in ('base_runs', 'reference_runs')
                        for run in proof[phase] for name in status_map(run['cases'])})
    if upstream_names is None:
        upstream_names = names
    return derive_split(proof['base_runs'], proof['reference_runs'], names, upstream_names=upstream_names), names


def discover_upstream(task, upstream_contract, reference_patch, output, repeats=2):
    """Run only the original suite before deciding whether authoring is allowed."""
    if repeats < 2:
        raise ValueError('Qualification needs at least two runs per source tree')
    task, upstream_contract, reference_patch, output = map(Path, (task, upstream_contract, reference_patch, output))
    target, config, spec = _prepare(task, upstream_contract, output)
    _seal(target, spec, discovery=True)
    proof = _measure_pair(target, config, spec, reference_patch, output, repeats, discovery=True)
    split, names = _split(proof)
    report = {'schema_version': 1, 'policy': POLICY, 'task': task.name,
              'state': 'upstream-has-f2p' if split['FAIL_TO_PASS'] else 'needs-generated-tests',
              'image_id': spec['image_id'], 'base_tree': spec['base_tree'], 'reference_tree': spec['reference_tree'],
              'task_fingerprint': task_fingerprint(task), 'input_contract_sha256': contract_hash(upstream_contract),
              'reference_patch_sha256': checksum(reference_patch), 'suite_sha256': suite_hash(spec),
              'upstream_case_ids': names, **split, 'measurements': proof,
              'discovered_at': datetime.now(timezone.utc).isoformat()}
    write_json(output / 'discovery.json', report)
    return report


def load_discovery(task, upstream_contract, reference_patch, directory):
    """Do not authorize fallback from stale, malformed or unbound evidence."""
    task, upstream_contract, reference_patch, directory = map(Path, (task, upstream_contract, reference_patch, directory))
    report = json.loads((directory / 'discovery.json').read_text())
    expected = {'policy': POLICY, 'task': task.name, 'task_fingerprint': task_fingerprint(task),
                'input_contract_sha256': contract_hash(upstream_contract),
                'reference_patch_sha256': checksum(reference_patch)}
    if any(report.get(key) != value for key, value in expected.items()):
        raise ValueError('Upstream discovery is stale or belongs to different inputs')
    root = directory / 'tasks' / task.name / 'tests'
    spec = json.loads((root / 'functional.json').read_text())
    validate_spec(spec, root, qualified=False, framework=ASSETS, discovery=True)
    if report.get('suite_sha256') != suite_hash(spec):
        raise ValueError('Upstream discovery suite identity changed')
    proof = report['measurements']
    for phase in ('base', 'reference'):
        runs = proof[phase + '_runs']
        for index, run in enumerate(runs):
            saved = directory / 'evidence' / (phase + '-' + str(index)) / 'measure.json'
            evidence = next((row for row in proof['evidence'] if row['source'] == phase and row['run'] == index), {})
            if checksum(saved) != evidence.get('result_sha256') or json.loads(saved.read_text()) != run:
                raise ValueError('Saved upstream discovery measurement changed')
            _check_measurement(run, spec, phase, saved.parent)
    split, names = _split(proof)
    if any(report.get(key) != split[key] for key in ('FAIL_TO_PASS', 'PASS_TO_PASS', 'excluded')) or names != report.get('upstream_case_ids'):
        raise ValueError('Upstream discovery split differs from its measurements')
    return report


def qualify_upstream_first(task, upstream_contract, reference_patch, output, *,
                           generated_contract=None, discovery=None, repeats=2):
    """Retain all native F2P/P2P and qualify a final, unmodified suite in fresh runs."""
    if repeats < 2:
        raise ValueError('Qualification needs at least two runs per source tree')
    task, upstream_contract, reference_patch, output = map(Path, (task, upstream_contract, reference_patch, output))
    if discovery is None:
        discovery = output.with_name(output.name + '-upstream-discovery')
        discover_upstream(task, upstream_contract, reference_patch, discovery, repeats)
    discovery = Path(discovery)
    prior = load_discovery(task, upstream_contract, reference_patch, discovery)
    if prior['FAIL_TO_PASS'] and generated_contract is not None:
        raise ValueError('Original suite already has F2P; generated tests are not allowed')
    if not prior['FAIL_TO_PASS'] and generated_contract is None:
        raise ValueError('Original suite has no stable F2P; a generated supplement is required')
    target, config, spec = _prepare(task, upstream_contract, output)
    names = prior['upstream_case_ids']
    discovery_spec = json.loads((discovery / 'tasks' / task.name / 'tests/functional.json').read_text())
    upstream_files = discovery_spec['files_sha256']
    spec['selection'] = {'strategy': 'upstream-first', 'upstream_case_ids': names,
                         'upstream_files_sha256': upstream_files}
    selected = prior['FAIL_TO_PASS'] + prior['PASS_TO_PASS']
    spec['cases'] = [{'id': name, 'source': 'upstream'} for name in sorted(selected)]
    if generated_contract is not None:
        spec['selection']['generated_reason'] = 'no-upstream-f2p'
        generated_contract = Path(generated_contract)
        generated = _draft(generated_contract)
        if generated.get('reference_tree', spec['reference_tree']) != spec['reference_tree']:
            raise ValueError('Generated supplement targets a different reference tree')
        _copy_assets(generated_contract, target / 'tests/contract', skip_spec=True)
        for key in ('build', 'build_timeout_sec', 'env', 'granularity', 'allowed_source_paths', 'protected_paths'):
            if key in generated:
                if key == 'env':
                    if any(spec.get('env', {}).get(name) != value for name, value in generated[key].items()):
                        raise ValueError('Generated supplement cannot change the shared upstream environment; set its build flags locally')
                elif key in {'allowed_source_paths', 'protected_paths'}:
                    spec[key] = sorted(set(spec.get(key, [])) | set(generated[key]))
                else:
                    spec[key] = generated[key]
        for case in generated['cases']:
            if case['id'] in names:
                raise ValueError('Generated case collides with an original test ID: ' + case['id'])
            spec['cases'].append({**case, 'source': 'generated'})
    _seal(target, spec)
    proof = _measure_pair(target, config, spec, reference_patch, output, repeats)
    split, _ = _split(proof, names + [case['id'] for case in spec['cases'] if case['source'] == 'generated'], upstream_names=names)
    spec.update({key: split[key] for key in ('FAIL_TO_PASS', 'PASS_TO_PASS')})
    proof.update(suite_sha256=suite_hash(spec), excluded=split['excluded'],
                 upstream_discovery={'path': str(discovery.resolve()), 'sha256': checksum(discovery / 'discovery.json'),
                                     'base_runs': prior['measurements']['base_runs'],
                                     'reference_runs': prior['measurements']['reference_runs'],
                                     'FAIL_TO_PASS': prior['FAIL_TO_PASS'],
                                     'PASS_TO_PASS': prior['PASS_TO_PASS'],
                                     'excluded': prior['excluded'],
                                     'upstream_sha256': upstream_identity(discovery_spec)},
                 qualified_at=datetime.now(timezone.utc).isoformat())
    spec['qualification'] = proof
    write_json(target / 'tests/functional.json', spec)
    config['metadata']['reward_policy'] = POLICY
    config['task']['version'] = '4.0.0'
    write_config(target / 'task.toml', config)
    require_contract(target, config)
    report = {'task': task.name, 'policy': POLICY, 'state': 'qualified',
              'f2p': spec['FAIL_TO_PASS'], 'p2p': spec['PASS_TO_PASS'],
              'excluded': split['excluded'], 'task_path': str(target.resolve()),
              'upstream_discovery': str(discovery.resolve()),
              'generated_used': generated_contract is not None}
    write_json(output / 'qualification.json', report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task', type=Path, required=True)
    parser.add_argument('--upstream-contract', type=Path, required=True)
    parser.add_argument('--reference-patch', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--generated-contract', type=Path)
    parser.add_argument('--discovery', type=Path)
    parser.add_argument('--discover-only', action='store_true')
    parser.add_argument('--repeats', type=int, default=2)
    args = parser.parse_args()
    if args.discover_only:
        report = discover_upstream(args.task, args.upstream_contract, args.reference_patch, args.output, args.repeats)
    else:
        report = qualify_upstream_first(args.task, args.upstream_contract, args.reference_patch, args.output,
                                       generated_contract=args.generated_contract, discovery=args.discovery, repeats=args.repeats)
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
