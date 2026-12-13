"""Measure the solver against a naive rebuild-everything baseline.

    python3 extras/bench.py                  # baseline total is ESTIMATED from a sample
    python3 extras/bench.py --full-baseline  # baseline total is MEASURED (slow at 10,000)

Each run is a fresh process, so peak memory is its own. Output goes to a
temporary folder that is removed afterwards. Offline, standard library only.
"""
import argparse
import json
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent  # the project folder, one level up
sys.path.insert(0, str(HERE))

import check
import solver

SIZES = ['1000', '10000']
SAMPLE = 20
REPEATS = {'entry': 200, 'baseline': 5}


def peak_mib():
    """Peak resident memory of this process, from the operating system."""
    if sys.platform == 'win32':
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('faults', wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in (
                    'peak', 'working', 'peak_paged', 'paged', 'peak_nonpaged',
                    'nonpaged', 'pagefile', 'peak_pagefile')]

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        query = ctypes.WinDLL('psapi', use_last_error=True).GetProcessMemoryInfo
        query.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        counters = Counters(cb=ctypes.sizeof(Counters))
        if not query(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        return counters.peak / 2 ** 20
    import resource
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (2 ** 20 if sys.platform == 'darwin' else 1024)


def changes(store, question):
    """Two versions of one simulated hold email, so every ingest is a real update."""
    view = solver.View(store, question)
    contract, _ = solver.agreement(view)
    owner = store.staff(view.org, solver.holder(view, view.now)[0])
    mail = {'id': 'bench-change', 'org': view.org, 'room': view.task['room'], 'at': question['at'],
            'thread': 'bench', 'sender': owner['email'], 'to': contract['desk'], 'subject': 'bench',
            'body': 'HOLD %s / simulated' % contract['lot'], 'delivery': 'delivered', 'files': []}
    return [mail, dict(mail, body='STATUS only, simulated')]


def target_question(store, questions):
    """First question that has a signed agreement and no receipt yet."""
    for question in questions:
        result = solver.answer(store, question)
        if result['followup'] and not result['followup']['receipt']:
            return question
    raise SystemExit('No open question to use for the update test')


def child(mode, folder, out, sample):
    """Run inside a subprocess: answer, record peak memory, then time one update."""
    questions = list(solver.read(folder, 'questions'))
    chosen = questions
    if mode == 'baseline' and sample:
        step = len(questions) / min(sample, len(questions))
        chosen = [questions[int(i * step)] for i in range(min(sample, len(questions)))]

    started = time.perf_counter()
    with open(out, 'w', encoding='utf-8') as sink:
        store = solver.Store.load(folder) if mode == 'entry' else None
        for question in chosen:
            if mode == 'baseline':
                store = solver.Store.load(folder)  # rebuild everything, every time
            sink.write(json.dumps(solver.answer(store, question)) + '\n')
    answering = time.perf_counter() - started
    peak = peak_mib()

    question = target_question(store, questions)
    versions = changes(store, question)
    timings = []
    for i in range(REPEATS[mode]):
        record = versions[i % 2]
        began = time.perf_counter()
        if mode == 'baseline':
            store = solver.Store.load(folder)
        store.ingest('mail', record)
        solver.answer(store, question)
        timings.append(time.perf_counter() - began)
    print(json.dumps({'peak': peak, 'answering': answering, 'answered': len(chosen),
                      'total': len(questions), 'update': statistics.median(timings)}))


def measure(mode, size, work, sample):
    folder = HERE / 'data' / size / 'renewal'
    out = work / ('%s-%s.jsonl' % (mode, size))
    command = [sys.executable, str(Path(__file__).resolve()), '--child', mode, str(folder),
               str(out), str(sample)]
    started = time.perf_counter()
    report = json.loads(subprocess.run(command, check=True, capture_output=True, text=True).stdout)
    wall = time.perf_counter() - started
    target = {r['q']: r for r in check.records(folder / 'checks.jsonl')}
    rows = list(check.records(out))
    correct = sum(check.sha(row[g]) == target[row['q']][g] for row in rows for g in solver.GROUPS)

    if mode == 'entry':
        # Time the real command on its own: startup, loading, answering and output.
        began = time.perf_counter()
        with open(out, 'w', encoding='utf-8') as sink:
            subprocess.run([sys.executable, str(HERE / 'solver.py'), str(folder)], check=True, stdout=sink)
        report['seconds'], report['estimated'] = time.perf_counter() - began, False
    elif report['answered'] == report['total']:
        repeats = report['update'] * REPEATS[mode]
        report['seconds'], report['estimated'] = wall - repeats, False
    else:
        report['seconds'] = report['answering'] / report['answered'] * report['total']
        report['estimated'] = True
    points = '%.2f' % (20 * correct / (len(target) * len(solver.GROUPS)))
    report['points'] = points if len(rows) == len(target) else (
        'not graded (sample %d/%d correct)' % (correct, len(rows) * len(solver.GROUPS)))
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--full-baseline', action='store_true', help='measure every baseline question')
    args = cli.parse_args()
    sample = 0 if args.full_baseline else SAMPLE
    print('Python %s on %s, %s' % (platform.python_version(), platform.platform(), platform.processor()))
    print('| People | Approach | Total seconds | Peak MiB | After one update (ms) | Checker /20 |')
    print('| ---: | --- | ---: | ---: | ---: | ---: |')
    with tempfile.TemporaryDirectory() as work:
        for size in SIZES:
            for mode in ('baseline', 'entry'):
                r = measure(mode, size, Path(work), sample)
                print('| %s | %s | %.2f%s | %.1f | %.2f | %s |' % (
                    size, mode.title(), r['seconds'], ' (ESTIMATE)' if r['estimated'] else '',
                    r['peak'], r['update'] * 1000, r['points']), flush=True)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--child']:
        child(sys.argv[2], Path(sys.argv[3]), sys.argv[4], int(sys.argv[5]))
    else:
        main()
