from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
FIXTURE = ROOT / 'fixture'
FILES = 24
CASES = 64
PROJECTS = ('p0', 'p1', 'p2')
EXPECTED = [(project, f'suite-{spec:02d}.spec.js', f'group {case // 8}', f'case {case:02d}')
            for project in PROJECTS for spec in range(FILES)
            for case in range(CASES) if case % 2 == 0]
SELECTED = re.compile(r'^  \[(\w+)\] › ([^:]+):\d+:\d+ › (group \d+) › (case \d+)$', flags=re.M)


def make_fixture():
    tests = FIXTURE / 'tests'
    tests.mkdir(parents=True)
    projects = [{'name': project} for project in PROJECTS]
    (FIXTURE / 'playwright.config.cjs').write_text(
        'module.exports = ' + json.dumps({'testDir': './tests', 'projects': projects}) + ';\n')
    for spec in range(FILES):
        source = ["const { test } = require(process.env.PW_PERF_TEST_MODULE);"]
        for group in range(CASES // 8):
            source.append(f"test.describe('group {group}', () => {{")
            for case in range(group * 8, group * 8 + 8):
                source.append(f"  test('case {case:02d}', () => {{}});")
            source.append("});")
        (tests / f'suite-{spec:02d}.spec.js').write_text('\n'.join(source) + '\n')
    (FIXTURE / 'selected.list').write_text(
        '\n'.join(f'[{project}] › {spec} › {group} › {case}'
                  for project, spec, group, case in EXPECTED) + '\n')


def measure(playwright, profile=None):
    env = {
        'PATH': os.environ['PATH'],
        'FORCE_COLOR': '0',
        'PLAYWRIGHT_TRANSFORM_CACHE_DIR': str(ROOT / 'cache'),
        'PW_PERF_TEST_MODULE': str(playwright / 'test.js'),
    }
    command = ['node']
    if profile:
        command += ['--cpu-prof', f'--cpu-prof-dir={ROOT}', f'--cpu-prof-name={profile.name}']
    command += [str(playwright / 'cli.js'), 'test',
                '--config=playwright.config.cjs', '--list', '--test-list=selected.list',
                '--workers=1']
    start = time.perf_counter()
    result = subprocess.run(command, cwd=FIXTURE, env=env, text=True,
                            capture_output=True, timeout=120)
    elapsed = time.perf_counter() - start
    actual = SELECTED.findall(result.stdout)
    if (result.returncode or result.stderr or actual != EXPECTED or
        f'Total: {len(EXPECTED)} tests in {FILES} files\n' not in result.stdout):
        raise RuntimeError(f'code={result.returncode}; tests={len(actual)}; '
                           f'expected={len(EXPECTED)}; first={actual[:3]}; '
                           f'stderr={result.stderr[:900]}; stdout={result.stdout[:900]}')
    digest = hashlib.sha256(result.stdout.encode()).hexdigest()
    return elapsed, digest


def summarize_profile(profile):
    data = json.loads(profile.read_text())
    nodes = {node['id']: node for node in data['nodes']}
    parents = {child: node['id'] for node in nodes.values() for child in node.get('children', [])}
    leaf = Counter()
    inclusive = Counter()
    for node_id, micros in zip(data['samples'], data['timeDeltas'], strict=True):
        seen = set()
        stack_index = node_id
        while stack_index is not None:
            frame = nodes[stack_index]['callFrame']
            url = frame['url']
            if url.startswith('file:'):
                url = '/'.join(url.split('/')[-2:])
            key = (url, frame['functionName'] or '(anonymous)', frame['lineNumber'] + 1)
            if stack_index == node_id:
                leaf[key] += micros
            if key not in seen:
                inclusive[key] += micros
                seen.add(key)
            stack_index = parents.get(stack_index)
    for label, counts in [('self', leaf), ('inclusive', inclusive)]:
        print(label, json.dumps(counts.most_common(22)))
    print('total_profiled_us', sum(data['timeDeltas']))


if sys.argv[1] == 'setup':
    make_fixture()
elif sys.argv[1] == 'profile':
    playwright = ROOT / 'node_modules' / 'playwright'
    warm_elapsed, digest = measure(playwright)
    print('warmup', round(warm_elapsed, 4), digest, flush=True)
    profile = ROOT / 'baseline.cpuprofile'
    elapsed, profiled_digest = measure(playwright, profile)
    assert profiled_digest == digest
    print('profile', round(elapsed, 4), profiled_digest, 'count', len(EXPECTED), 'errors', 0)
    summarize_profile(profile)
elif sys.argv[1] == 'compare':
    from statistics import median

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
    print('selected_tests', len(EXPECTED), 'output_sha256', digests.pop(), 'errors', 0)
    assert max(samples['candidate']) < min(samples['base']), 'Trial ranges overlap'

else:
    raise ValueError(sys.argv[1])
