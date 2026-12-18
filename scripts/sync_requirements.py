#!/usr/bin/env python3
"""Regenerate requirements.txt from uv.lock unless it already matches.

Pins and markers must match `uv export` exactly and every hash in uv.lock must be
present. Extra hashes are allowed: Dependabot adds hashes for wheels uv.lock omits.
"""

import subprocess  # noqa: S404
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS = ROOT / 'requirements.txt'
UV_EXPORT = ['uv', 'export', '--locked', '--no-dev', '--no-emit-project', '--no-header', '--no-annotate', '--quiet']


def parse(text: str) -> dict[str, set[str]]:
    """Return {'name==version ; marker': hashes} from hashed requirements text."""
    reqs: dict[str, set[str]] = {}
    hashes: set[str] = set()
    for line in text.splitlines():
        if line[:1].isalnum():
            hashes = set()
            reqs[line.split('--hash=')[0].rstrip(' \\')] = hashes
        hashes.update(tok.removeprefix('--hash=') for tok in line.split() if tok.startswith('--hash='))
    return reqs


def problems(expected: dict[str, set[str]], actual: dict[str, set[str]]) -> list[str]:
    errors = [f'{req} is missing' for req in sorted(expected.keys() - actual.keys())]
    errors += [f'{req} is not in uv.lock' for req in sorted(actual.keys() - expected.keys())]
    errors += [
        f'{req} lacks {len(hashes - actual[req])} hash(es) from uv.lock'
        for req, hashes in sorted(expected.items())
        if req in actual and not hashes <= actual[req]
    ]
    return errors


def main() -> int:
    exported = subprocess.run(UV_EXPORT, cwd=ROOT, capture_output=True, text=True, check=False)  # noqa: S603
    if exported.returncode != 0:
        print(exported.stderr, file=sys.stderr)
        return 1
    current = REQUIREMENTS.read_text() if REQUIREMENTS.exists() else ''
    errors = problems(parse(exported.stdout), parse(current))
    if not errors:
        return 0
    REQUIREMENTS.write_text(exported.stdout)
    print('requirements.txt did not match uv.lock and was regenerated:', *errors, sep='\n  ', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
