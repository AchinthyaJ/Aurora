"""Linux comparative timings. Run after make bootstrap, pass --desktop to also open six Fusion windows."""
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT / 'tests/unit'))
import test_replay as fixture


def measure(cmd, **env):
    with tempfile.TemporaryFile() as log:
        start = time.monotonic()
        child = subprocess.Popen(cmd, stdout=log, stderr=log, env={**os.environ, **env})
        _, status, usage = os.wait4(child.pid, 0)
        child.returncode = os.waitstatus_to_exitcode(status)
        elapsed = time.monotonic() - start
        log.seek(0)
        output = log.read().decode(errors='replace')
        if child.returncode:
            raise RuntimeError((cmd, child.returncode, output[-1200:]))
        row = dict(ms=round(elapsed * 1000, 2), peak_kib=usage.ru_maxrss,
                   cpu_pct=round((usage.ru_utime + usage.ru_stime) * 100 / elapsed, 1),
                   exit=child.returncode)
        for line in output.splitlines():
            if line.startswith('{"event":"aurora_fusion_perf"'):
                row['window'] = json.loads(line)
        return row


def benchmark(tmp, native):
    project = tmp / ('toolbench-native' if native else 'toolbench-reference')
    shutil.copytree('examples/fullstack-app', project, ignore=shutil.ignore_patterns('.aurora-cache'))
    cli = ['build/aurora'] if native else [sys.executable, 'src/cli/aurora.py']
    helper = ['build/aurora-replay-export'] if native else [sys.executable, 'src/cli/replay_export.py']
    bundle = tmp / 'incident.aurora'
    bundle.write_bytes(fixture.rp.encode_bundle(fixture._payload([fixture._exchange()])))
    (tmp / 'events.jsonl').write_text('{"id":"ev-000001","t_s":1.23,"kind":"ipc","status":"FAILED","detail":"offline","confirmed":true}\n')
    report = tmp / 'report.aurbug'
    archive = tmp / 'report.zip'
    zipper = [*cli, 'replay', 'zip', report, '--out', archive] if native else [
        sys.executable, '-c', "import sys,pathlib;sys.path.insert(0,'src/cli');import replay_send as r;"
        "pathlib.Path(sys.argv[2]).write_bytes(r.package(r.read_bundle(pathlib.Path(sys.argv[1]))))", report, archive]
    result = {}
    for key, args in {
        'help': [*cli, '--help'],
        'aot': [*cli, 'aot', 'examples/showcase', '--out', tmp / 'aot'],
        'contracts': [*cli, 'contracts', 'generate', 'examples/showcase', '--out', tmp / 'contracts'],
        'inspect': [*cli, 'replay', 'inspect', bundle],
        'export': [*helper, 'export', '--session', tmp, '--dropped', '0', '--refused', '0', '--screenshots', 'no'],
        'zip': zipper,
    }.items():
        result[key] = []
        for _ in range(3):
            if key == 'zip':
                archive.unlink(missing_ok=True)
            result[key].append(measure(args))
    result['archive_bytes'] = archive.stat().st_size
    for stage in ('cold', 'cached', 'incremental'):
        if stage == 'incremental':
            source = project / 'src/main.artha'
            source.write_text(source.read_text().replace('/health', '/healthy'))
        result[stage] = measure([*cli, 'build', project, '--profile=dev'], ARTHA_CACHE_DIR=str(tmp/'compiler-cache'))
    result['web_bytes'] = (ROOT / 'build/dev' / project.name).stat().st_size
    result['desktop_build'] = measure([*cli, 'build', 'examples/fugo-desktop', '--desktop'])
    exe = ROOT / 'build/dev/fugo-desktop-desktop'
    result['launcher_bytes'] = exe.stat().st_size
    if "--desktop" in sys.argv:
        result['desktop'] = [measure([exe], AURORA_FUSION_AUTO_CLOSE_MS='2000', AURORA_FUSION_PERF='1') for _ in range(3)]
    return result


if __name__ == '__main__':
    results = dict(platform=platform.platform(), python=platform.python_version(),
                   compiler=subprocess.check_output(['arthac','--version'], text=True).strip(),
                   cli_bytes=Path('build/aurora').stat().st_size)
    for key in ('reference','native'):
        with tempfile.TemporaryDirectory() as folder:
            results[key] = benchmark(Path(folder), key == 'native')
    print(json.dumps(results, indent=2))
