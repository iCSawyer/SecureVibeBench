"""The compatibility entry point delegates to the original-suite gate."""

from pathlib import Path

from tools.functional import qualify, upstream


def test_compatibility_entrypoint_cannot_skip_upstream_first(monkeypatch):
    calls = []
    def gate(*args, **kwargs):
        calls.append((args, kwargs))
        return {'state': 'qualified'}
    monkeypatch.setattr(upstream, 'qualify_upstream_first', gate)
    values = [Path(name) for name in ['task', 'upstream', 'reference.patch', 'output']]
    result = qualify.qualify(*values, repeats=3, generated_contract=Path('generated'), discovery=Path('discovery'))
    assert result == {'state': 'qualified'}
    assert calls == [(tuple(values), {'repeats': 3, 'generated_contract': Path('generated'), 'discovery': Path('discovery')})]
