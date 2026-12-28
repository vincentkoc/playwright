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


def measure(playwright, launcher=None):
    launcher = launcher or (playwright / 'cli.js')
    env = {
        'PATH': os.environ['PATH'],
        'FORCE_COLOR': '0',
        'PLAYWRIGHT_TRANSFORM_CACHE_DIR': str(ROOT / 'cache'),
        'PW_PERF_TEST_MODULE': str(playwright / 'test.js'),
    }
    command = ['node', str(launcher), 'test', '--config=playwright.config.cjs',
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
    argv = report['config']['argv']
    assert argv[1] == str(launcher)
    assert argv[2:] == command[2:]
    argv[1] = 'playwright/cli.js'
    del report['stats']['duration']
    del report['stats']['startTime']
    return elapsed, report


def digest(report):
    return hashlib.sha256(json.dumps(report, separators=(',', ':')).encode()).hexdigest()


def first_difference(expected, actual, path='$'):
    if type(expected) is not type(actual):
        return path
    if isinstance(expected, dict):
        if tuple(expected) != tuple(actual):
            return path
        for key, expected_item in expected.items():
            difference = first_difference(expected_item, actual[key], f'{path}/{key}')
            if difference:
                return difference
        return None
    if isinstance(expected, list):
        if len(expected) != len(actual):
            return path
        for index, (expected_item, actual_item) in enumerate(zip(expected, actual, strict=True)):
            difference = first_difference(expected_item, actual_item, f'{path}/{index}')
            if difference:
                return difference
        return None
    return path if expected != actual else None


def assert_same_report(expected, expected_digest, actual, label):
    if digest(actual) != expected_digest:
        difference = first_difference(expected, actual) or '$'
        raise AssertionError(f'{label}: report mismatch at {difference}')


if sys.argv[1] == 'setup':
    make_fixture()
elif sys.argv[1] == 'compare':
    targets = dict(zip(('base', 'candidate'), map(Path, sys.argv[2:]), strict=True))
    samples = {label: [] for label in targets}
    _, reference = measure(targets['base'])
    reference_digest = digest(reference)
    alias = ROOT / 'baseline-cli.js'
    alias.symlink_to(targets['base'] / 'cli.js')
    _, alias_report = measure(targets['base'], alias)
    assert_same_report(reference, reference_digest, alias_report, 'A/A distinct launcher control')
    print('A/A identical normalized report with two checked launcher paths', flush=True)
    for label, target in targets.items():
        _, report = measure(target)
        assert_same_report(reference, reference_digest, report, f'{label} warmup')
    for trial in range(9):
        order = tuple(targets) if trial % 2 == 0 else tuple(reversed(targets))
        for label in order:
            elapsed, report = measure(targets[label])
            assert_same_report(reference, reference_digest, report, f'{label} trial {trial + 1}')
            samples[label].append(elapsed)
            print(f'trial {trial + 1} {label} {elapsed:.6f}s', flush=True)
    for label, observed in samples.items():
        print(f'{label}: n={len(observed)} median={median(observed):.6f}s '
              f'range={min(observed):.6f}–{max(observed):.6f}s')
    print('specs', CASES, 'project_entries', CASES * len(PROJECTS),
          'normalized_json_sha256', reference_digest, 'errors', 0)
    assert max(samples['candidate']) < min(samples['base']), 'Trial ranges overlap'
else:
    raise ValueError(sys.argv[1])
