"""Synthetic qualification records for host-only tests, never release evidence."""
import copy
import uuid

from securevibebench_evaluation.harbor_assets.differential import derive_split, upstream_identity


def retain_discovery(spec):
    spec['selection']['upstream_files_sha256'] = dict(spec['files_sha256'])
    names = spec['selection']['upstream_case_ids']
    evidence = {'upstream_sha256': upstream_identity(spec)}
    for phase in ('base', 'reference'):
        evidence[phase + '_runs'] = []
        for run in spec['qualification'][phase + '_runs']:
            original = copy.deepcopy(run)
            original['measurement_id'] = uuid.uuid4().hex
            original['cases'] = {name: result for name, result in original['cases'].items() if name in names}
            evidence[phase + '_runs'].append(original)
    evidence.update(derive_split(evidence['base_runs'], evidence['reference_runs'], names, upstream_names=names))
    spec['qualification']['upstream_discovery'] = evidence
