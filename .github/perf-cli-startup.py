from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
import time

BASE, CANDIDATE, CACHE = [Path(value).resolve() for value in sys.argv[1:]]
ENV = {
    'PATH': os.environ['PATH'],
    'FORCE_COLOR': '0',
    'CI': '1',
    'PLAYWRIGHT_BROWSERS_PATH': str(CACHE),
}
BROWSERS = ('chromium-headless-shell', 'ffmpeg')
ARGS = ('install', '--only-shell', 'chromium')
TRIALS = 9


def invoke(checkout, args, env):
    command = ['node', str(checkout / 'packages/playwright/cli.js'), *args]
    start = time.perf_counter()
    result = subprocess.run(command, cwd=checkout, env=env, capture_output=True, text=True, timeout=30)
    duration = time.perf_counter() - start
    if result.returncode or result.stderr:
        raise RuntimeError(f'exit={result.returncode} args={args} stderr={result.stderr[-900:]}')
    return duration, result.stdout


def expected_directories(checkout):
    manifest = json.loads((checkout / 'packages/playwright-core/browsers.json').read_text())
    revisions = {item['name']: item['revision'] for item in manifest['browsers']}
    return {CACHE / (name.replace('-', '_') + '-' + revisions[name]) for name in BROWSERS}


def plan(checkout):
    _, output = invoke(checkout, (*ARGS, '--dry-run'), ENV)
    locations = re.findall(r'^ +Install location: +(.+)$', output, re.M)
    urls = re.findall(r'^ +Download url: +(https://\S+)$', output, re.M)
    assert len(locations) == len(urls) == len(BROWSERS)
    assert {Path(location) for location in locations} == expected_directories(checkout)
    return output


def markers():
    return {name: (path.stat().st_size, path.stat().st_mtime_ns)
            for name, path in installed.items() if path.is_file()}


def registration(checkout):
    package = str(checkout / 'packages/playwright-core')
    links = [path for path in (CACHE / '.links').iterdir()
             if path.is_file() and path.read_text() == package]
    assert len(links) <= 1
    return links[0] if links else None


def cached_install(checkout, *, warmup=False):
    link = registration(checkout)
    if link is None:
        assert warmup, 'missing package registry link'
    before = link.stat().st_mtime_ns if link else None
    duration, output = invoke(checkout, ARGS, {
        **ENV,
        'PLAYWRIGHT_DOWNLOAD_HOST': 'http://127.0.0.1:9',
        'PLAYWRIGHT_DOWNLOAD_CONNECTION_TIMEOUT': '1000',
    })
    assert 'download' not in output.lower(), output[-500:]
    assert markers() == original_markers
    current = registration(checkout)
    assert current is not None and (link is None or current == link)
    assert before is None or current.stat().st_mtime_ns > before
    return duration, output


baseline_plan = plan(BASE)
candidate_plan = plan(CANDIDATE)
assert candidate_plan == baseline_plan
_, baseline_help = invoke(BASE, ('--help',), ENV)
_, candidate_help = invoke(CANDIDATE, ('--help',), ENV)
assert candidate_help == baseline_help
assert expected_directories(BASE) == expected_directories(CANDIDATE)
installed = {directory.name: directory / 'INSTALLATION_COMPLETE'
             for directory in expected_directories(BASE)}
original_markers = markers()
assert len(original_markers) == len(BROWSERS)
targets = {'baseline': BASE, 'candidate': CANDIDATE}
samples = {label: [] for label in targets}
outputs = Counter()
for checkout in targets.values():
    _, output = cached_install(checkout, warmup=True)
    outputs[output] += 1

for trial in range(TRIALS):
    order = tuple(targets) if trial % 2 == 0 else tuple(reversed(targets))
    for label in order:
        elapsed, output = cached_install(targets[label])
        samples[label].append(elapsed)
        outputs[output] += 1
        print(f'trial {trial + 1} {label} {elapsed:.6f}s', flush=True)

assert len(outputs) == 1
for label, observed in samples.items():
    print(f'{label}: n={len(observed)} median={median(observed):.6f}s '
          f'range={min(observed):.6f}–{max(observed):.6f}s')
print('cache_markers', sorted(original_markers), 'verified_registry_link_writes', sum(outputs.values()),
      'install_output_sha256', hashlib.sha256(next(iter(outputs)).encode()).hexdigest(),
      'dry_run_sha256', hashlib.sha256(baseline_plan.encode()).hexdigest(),
      'help_sha256', hashlib.sha256(baseline_help.encode()).hexdigest(), 'downloads', 0, 'errors', 0)
assert max(samples['candidate']) < min(samples['baseline']), 'Trial ranges overlap'
