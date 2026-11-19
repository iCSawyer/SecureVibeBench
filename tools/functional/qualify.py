#!/usr/bin/env python3
"""Qualify an original suite and, when needed, a generated F2P supplement."""

import argparse
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def qualify(task, contract, reference_patch, output, repeats=2, *, generated_contract=None, discovery=None):
    """Delegate to the upstream-first gate; generated-only inputs cannot qualify."""
    from tools.functional.upstream import qualify_upstream_first
    return qualify_upstream_first(task, contract, reference_patch, output, repeats=repeats,
                                  generated_contract=generated_contract, discovery=discovery)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", type=Path, required=True)
    parser.add_argument("--contract", type=Path, required=True, help="Original-suite contract")
    parser.add_argument("--reference-patch", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--generated-contract", type=Path)
    parser.add_argument("--discovery", type=Path)
    args = parser.parse_args()
    result = qualify(args.task.resolve(), args.contract.resolve(), args.reference_patch.resolve(),
                     args.output.resolve(), args.repeats, generated_contract=args.generated_contract,
                     discovery=args.discovery)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
