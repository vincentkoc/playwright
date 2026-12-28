import hashlib
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
FIXTURE = ROOT / 'fixture'
CASES = 4096
PROJECTS = tuple(f'p{i}' for i in range(6))


def make_fixture():
    tests = FIXTURE / 'tests'
    tests.mkdir(parents=True)
    config = {'testDir': './tests', 'projects': [{'name': project} for project in PROJECTS]}
    (FIXTURE / 'playwright.config.cjs').write_text('module.exports = ' + json.dumps(config) + ';\n')
    (tests / 'data.spec.js').write_text(
        "const { test } = require(process.env.PW_PERF_TEST_MODULE);\n"
        f"for (let i = 0; i < {CASES}; ++i)\n"
        "  test('case-' + String(i).padStart(4, '0'), () => {});\n")


def measure(playwright):
    env = {
        'PATH': os.environ['PATH'],
        'FORCE_COLOR': '0',
        'PLAYWRIGHT_TRANSFORM_CACHE_DIR': str(ROOT / 'cache'),
        'PW_PERF_TEST_MODULE': str(playwright / 'test.js'),
    }
    command = ['node', str(playwright / 'cli.js'), 'test', '--config=playwright.config.cjs',
               '--list', '--reporter=json', '--workers=1']
    start = time.perf_counter()
    result = subprocess.run(command, cwd=FIXTURE, env=env, text=True, capture_output=True, timeout=120)
    elapsed = time.perf_counter() - start
    if result.returncode or result.stderr:
        raise RuntimeError(f'exit={result.returncode} stderr={result.stderr[:900]}')
    report = json.loads(result.stdout)
    assert not report['errors']
    assert len(report['suites']) == 1
    specs = report['suites'][0]['specs']
    assert len(specs) == CASES
    for index, spec in enumerate(specs):
        assert spec['title'] == f'case-{index:04d}'
        assert tuple(test['projectName'] for test in spec['tests']) == PROJECTS
    del report['stats']['duration']
    del report['stats']['startTime']
    digest = hashlib.sha256(json.dumps(report, separators=(',', ':')).encode()).hexdigest()
    return elapsed, digest


if sys.argv[1] == 'setup':
    make_fixture()
elif sys.argv[1] == 'compare':
    targets = dict(zip(('base', 'candidate'), map(Path, sys.argv[2:]), strict=True))
    samples = {label: [] for label in targets}
    digests = set()
    for label, target in targets.items():
        _, digest = measure(target)
        digests.add(digest)
    for trial in range(9):
        order = tuple(targets) if trial % 2 == 0 else tuple(reversed(targets))
        for label in order:
            elapsed, digest = measure(targets[label])
            samples[label].append(elapsed)
            digests.add(digest)
            print(f'trial {trial + 1} {label} {elapsed:.6f}s', flush=True)
    assert len(digests) == 1
    for label, observed in samples.items():
        print(f'{label}: n={len(observed)} median={median(observed):.6f}s '
              f'range={min(observed):.6f}–{max(observed):.6f}s')
    print('specs', CASES, 'project_entries', CASES * len(PROJECTS),
          'normalized_json_sha256', digests.pop(), 'errors', 0)
    assert max(samples['candidate']) < min(samples['base']), 'Trial ranges overlap'
else:
    raise ValueError(sys.argv[1])
