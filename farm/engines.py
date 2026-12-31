"""Engine wrappers: compile the third-party C++ engines and talk their line protocols.

Protocols follow goodpjw2008's public drivers (wj_driver.py / atakan_driver.py in the Apache-2.0 dataset
"santa-2026-dag-lns-programs"); every returned program is replayed by the referee before it counts.

Wang Jakie strategies, seeded protocol (one job):
    line 1: <limit> <registers> <rounds> 0 <seed>
    line 2: <n_start> <starts...>
    line 3: <n_targets> <targets...>            (sorted, unique)
    line 4: <n_tapes>  then per tape: <len> and its instructions "op x y d"
    batch = first line <n_jobs>, then the jobs. Output: one line per job: <len> op x y d op x y d ...
    The unseeded strategies take a single tape (the best program).
Atakan optimizers (one case):
    line 1: <pid> <limit> <n_start> <n_targets> <n_prog>
    line 2: starts ; line 3: targets ; then instructions "op x y d"
    args: one of the settings below, {salt} replaced by a random number.
    Output per case: <pid> <n> <stats...> then n instruction lines.
"""
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WJ = {"wj_anneal_diverse": "third_party/hansen_wang/anneal_diverse.cpp",  # Wang Jakie, diverse-archive variant
      "wj_anneal_seeded": "third_party/wangjakie_strategies/anneal_seeded.cpp",
      "wj_incremental_seeded": "third_party/wangjakie_strategies/incremental_seeded.cpp",
      "wj_anneal": "third_party/wangjakie_strategies/anneal.cpp",
      "wj_compact_rotate": "third_party/wangjakie_strategies/compact_rotate.cpp"}
AK = {"ak_frontier": "third_party/atakan_optimizers/elf_multiplier_frontier.cpp",
      "ak_closure": "third_party/atakan_optimizers/elf_interface_closure.cpp"}
VSA = {"vsa4": "third_party/vsa/vsa4.cpp",
     "vsa_sched": "third_party/vsa/vsa_sched.cpp",
     "vsa_isa": "third_party/vsa/vsa_isa.cpp"}
AK_SETTINGS = {"ak_frontier": ["8 4200 9 10 9 {salt} 1500", "14 8000 12 13 9 {salt} 3000", "8 4200 9 10 13 {salt} 1500"],
               "ak_closure": ["90 26 7 {salt} 4150", "92 32 4 {salt} 5250", "100 28 9 {salt} 4950"]}
SEEDED = ("wj_anneal_diverse", "wj_anneal_seeded", "wj_incremental_seeded")


def compile_engines(bindir="/tmp/farm-bin"):
    """g++ -O3 all engines; returns {name: exe or None}."""
    os.makedirs(bindir, exist_ok=True)
    out = {}
    for group in (WJ, AK, VSA):
        for name, rel in group.items():
            src = os.path.join(ROOT, rel)
            exe = os.path.join(bindir, name)
            if os.path.exists(exe) and os.path.getmtime(exe) >= os.path.getmtime(src):
                out[name] = exe
                continue
            try:
                cc = subprocess.run(["g++", "-O3", "-march=native", "-std=c++20", "-pthread", "-I", os.path.dirname(src),
                                     "-o", exe, src], capture_output=True, text=True, timeout=600)
            except (OSError, subprocess.TimeoutExpired) as e:
                cc = subprocess.CompletedProcess([], 1, "", str(e))
            if cc.returncode != 0:
                print("compile failed", name, cc.stderr[-400:], flush=True)
                out[name] = None
            else:
                out[name] = exe
    out['_bindir'] = bindir
    return out


class Engines:
    def __init__(self, P, replay, bins, log=print, workers=None):
        self.P, self.replay, self.bins, self.log = P, replay, bins, log
        self.workers = workers or max(1, os.cpu_count() or 1)
        self.stats = {"done": 0, "fail": 0, "skip": 0}

    # ---- Wang Jakie strategies
    def wj(self, name, k, rounds, seed, tapes, timeout=600):
        """One seeded-protocol job; returns the programs (0 or 1) that pass the referee."""
        st, tg, L, R = self.P[k]
        ts = sorted(set(tg))
        rows = ["%d %d %d 0 %d" % (L, R, rounds, seed % 2**32), " ".join(map(str, (len(st), *st))),
                " ".join(map(str, (len(ts), *ts))), str(len(tapes))]
        for t in tapes:
            rows.append(str(len(t)))
            rows += ["%s %d %d %d" % (op, x, y, d) for op, x, y, d in t]
        self.stats["done"] += 1
        try:
            out = subprocess.run([self.bins[name]], input="1\n" + "\n".join(rows) + "\n", capture_output=True, text=True,
                                 timeout=timeout).stdout
        except subprocess.TimeoutExpired:
            self.stats["fail"] += 1
            return []
        progs = []
        for line in out.splitlines():
            tok = line.split()
            if not tok or not tok[0].isdigit():
                continue
            prog = [[tok[i], int(tok[i + 1]), int(tok[i + 2]), int(tok[i + 3])] for i in range(1, len(tok) - 3, 4)]
            if prog and self.replay(self.P[k], prog) is not None:
                progs.append(prog)
        return progs

    # ---- Atakan optimizers (start program defaults to the current best)
    def ak(self, name, k, setting, salt, timeout=600, start=None):
        st, tg, L, R = self.P[k]
        prog = start if start is not None else self.base[k]
        ts = sorted(set(tg))
        text = "\n".join(["%s %d %d %d %d" % (k, L, len(st), len(ts), len(prog)), " ".join(map(str, st)), " ".join(map(str, ts))]
                         + ["%s %d %d %d" % (op, x, y, d) for op, x, y, d in prog]) + "\n"
        try:
            out = subprocess.run([self.bins[name]] + setting.format(salt=salt).split(), input=text, capture_output=True,
                                 text=True, timeout=timeout).stdout
            self.stats["done"] += 1
        except subprocess.TimeoutExpired:
            self.stats["fail"] += 1
            return []
        lines = out.splitlines()
        progs, pos = [], 0
        while pos < len(lines):
            head = lines[pos].split()
            pos += 1
            if len(head) < 2 or head[0] != k:
                continue
            try:
                n = int(head[1])
            except ValueError:
                continue
            prog = [[x[0], int(x[1]), int(x[2]), int(x[3])] for x in (l.split() for l in lines[pos:pos + n])]
            pos += n
            if prog and self.replay(self.P[k], prog) is not None:
                progs.append(prog)
        return progs

    def run(self, jobs, deadline):
        """jobs: list of callables, one per engine process; unstarted jobs are skipped once the deadline passed."""
        def work(job):
            if time.time() > deadline:
                self.stats["skip"] += 1
                return
            try:
                job()
            except Exception as e:  # an engine crash must not kill the worker
                self.stats["fail"] += 1
                self.log("job error: %s" % str(e)[:200])
        with ThreadPoolExecutor(self.workers) as ex:
            list(ex.map(work, jobs))
