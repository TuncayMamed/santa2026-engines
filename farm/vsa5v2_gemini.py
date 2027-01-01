#!/usr/bin/env python3
"""vsa5eng_v2.py - Hybrid Annealing Orchestrator for Santa 2026 Elf Calculator.

Orchestrates compiled C++ value-set annealer (vsa4) and register allocator (vsa_sched)
with adaptive donor management, elite program chaining, tabu-diversified restarts,
and length-focused candidate selection.

Usage:
    python3 vsa5eng_v2.py T seed workdir [1long]

Stdin:
    P pid ns starts... nt targets... L regs nprog + nprog instruction lines
    [D nd donors...]
    [E m (len (op a b c)*len)*m]

Stdout:
    R pid oldlen newlen + program lines   (on strict improvements)
    A pid len + program lines            (final elite output if requested)
    B pid orig closest final             (telemetry)
"""

import collections
import os
from pathlib import Path
import subprocess
import sys
import time

MAX_SAFE_DONORS = 500
TIME_MARGIN_EXIT = 15.0
TIME_MARGIN_LOOP = 22.0


def apply_op(op, a, b):
    """Elf Calculator arithmetic specification."""
    if op == '+':
        return a + b
    if op == '-':
        return a - b if a > b else None
    if op == '*':
        return a * b
    if op == '/':
        return a // b if b > 0 and a % b == 0 else None
    return None


def replay_program(starts, regs_count, L, prog, targets=None):
    """Replay instruction stream against official environment constraints.
    
    Returns (valid, intermediate_vals, produced_targets)
    """
    if not prog:
        return False, [], set()
    regs = list(starts) + [0] * max(0, regs_count - len(starts))
    regs = regs[:regs_count]
    intermediates = []
    produced = set()
    tset = set(targets) if targets else set()

    for ins in prog:
        if len(ins) != 4:
            return False, [], set()
        op, a, b, c = ins[0], int(ins[1]), int(ins[2]), int(ins[3])
        if not (0 <= a < regs_count and 0 <= b < regs_count and 0 <= c < regs_count):
            return False, [], set()
        va, vb = regs[a], regs[b]
        res = apply_op(op, va, vb)
        if res is None or res < 1 or res > L:
            return False, [], set()
        regs[c] = res
        intermediates.append(res)
        if res in tset:
            produced.add(res)

    if targets and len(produced) != len(tset):
        return False, intermediates, produced
    return True, intermediates, produced


class Orchestrator:
    def __init__(self, t_limit, seed, workdir, mode_1long=False):
        self.t0 = time.time()
        self.T = max(10.0, float(t_limit))
        self.seed = int(seed)
        self.W = Path(workdir)
        self.mode_1long = bool(mode_1long)

        self.vsa4_bin = str(self.W / 'vsa4')
        self.vsa_sched_bin = str(self.W / 'vsa_sched')
        self._check_binaries()

        # Puzzle parameters
        self.pid = ""
        self.starts = []
        self.sset = set()
        self.targets = []
        self.tset = set()
        self.L = 0
        self.regs = 48
        
        # State tracking
        self.orig_n = 0
        self.best_n = 0
        self.best_prog = []
        self.closest_c = 0
        self.best_uvals = []

        # Donor intelligence
        self.external_donors = []
        self.donor_freq = collections.Counter()
        self.donor_tabu = collections.defaultdict(int)
        self.elite_programs = []

    def _check_binaries(self):
        if not (os.path.isfile(self.vsa4_bin) and os.access(self.vsa4_bin, os.X_OK)):
            print(f"vsa5eng: BINARY MISSING or not executable: {self.vsa4_bin}", file=sys.stderr, flush=True)
            sys.exit(1)
        if not (os.path.isfile(self.vsa_sched_bin) and os.access(self.vsa_sched_bin, os.X_OK)):
            print(f"vsa5eng: BINARY MISSING or not executable: {self.vsa_sched_bin}", file=sys.stderr, flush=True)
            sys.exit(1)

    def parse_input(self, raw_tokens):
        if not raw_tokens or raw_tokens[0] != 'P':
            raise ValueError("Input header must start with 'P'")
        
        self.pid = raw_tokens[1]
        idx = 2
        
        ns = int(raw_tokens[idx]); idx += 1
        self.starts = [int(x) for x in raw_tokens[idx:idx + ns]]; idx += ns
        self.sset = set(self.starts)
        
        nt = int(raw_tokens[idx]); idx += 1
        self.targets = [int(x) for x in raw_tokens[idx:idx + nt]]; idx += nt
        self.tset = set(self.targets)
        
        self.L = int(raw_tokens[idx]); idx += 1
        self.regs = int(raw_tokens[idx]); idx += 1
        nprog = int(raw_tokens[idx]); idx += 1
        
        base_prog = []
        for _ in range(nprog):
            base_prog.append([raw_tokens[idx], int(raw_tokens[idx + 1]), int(raw_tokens[idx + 2]), int(raw_tokens[idx + 3])])
            idx += 4

        self.orig_n = nprog
        self.best_n = nprog
        self.closest_c = nprog
        self.best_prog = base_prog

        ok, base_vals, _ = replay_program(self.starts, self.regs, self.L, base_prog, self.targets)
        if ok:
            self.best_uvals = [v for v in dict.fromkeys(base_vals) if v not in self.sset]
            for v in self.best_uvals:
                self.donor_freq[v] += 2

        # Optional D-block (donors) & E-block (elite archives)
        while idx < len(raw_tokens):
            tag = raw_tokens[idx]
            if tag == 'D':
                nd = int(raw_tokens[idx + 1])
                raw_d = [int(x) for x in raw_tokens[idx + 2:idx + 2 + nd]]
                idx += 2 + nd
                for d in raw_d:
                    if 1 <= d <= self.L and d not in self.sset:
                        self.donor_freq[d] += 1
                        self.external_donors.append(d)
            elif tag == 'E':
                idx += 1
                nelites = int(raw_tokens[idx]); idx += 1
                for _ in range(nelites):
                    elen = int(raw_tokens[idx]); idx += 1
                    eprog = []
                    for _ in range(elen):
                        eprog.append([raw_tokens[idx], int(raw_tokens[idx+1]), int(raw_tokens[idx+2]), int(raw_tokens[idx+3])])
                        idx += 4
                    valid, evals, _ = replay_program(self.starts, self.regs, self.L, eprog, self.targets)
                    if valid:
                        for v in evals:
                            if v not in self.sset:
                                self.donor_freq[v] += 3
                        if elen < self.best_n:
                            self.best_n = elen
                            self.best_prog = eprog
                            self.best_uvals = [v for v in dict.fromkeys(evals) if v not in self.sset]
                            self.emit_improvement(self.orig_n, self.best_n, self.best_prog)
            else:
                idx += 1

    def emit_improvement(self, old_len, new_len, prog):
        print(f"R {self.pid} {old_len} {new_len}", flush=True)
        for ins in prog:
            print(f"{ins[0]} {ins[1]} {ins[2]} {ins[3]}", flush=True)

    def select_donors(self, round_num, count=300):
        """Dynamic tabu and frequency-ranked donor extraction."""
        current_uvals = set(self.best_uvals)
        candidates = []
        for val, freq in self.donor_freq.items():
            if val in current_uvals or val in self.sset or val in self.tset or val > self.L:
                continue
            if self.donor_tabu[val] > round_num:
                continue
            candidates.append((freq, val))
        
        candidates.sort(key=lambda item: item[0], reverse=True)
        chosen = [val for _, val in candidates[:count]]
        return chosen

    def build_vsa4_input(self, uvals, donors):
        tgts = sorted(self.tset)
        tokens = [self.pid, self.L, len(self.starts), *self.starts, len(tgts), *tgts, len(uvals), *uvals]
        if donors:
            tokens.extend([len(donors), *donors])
        return ' '.join(map(str, tokens)) + '\n'

    def schedule_durations(self):
        rem = self.T - (time.time() - self.t0) - TIME_MARGIN_EXIT
        if rem <= 0:
            return []
        if self.mode_1long and self.T >= 250:
            return [rem * 0.90]
        if self.T >= 1200:
            return [rem * 0.42, rem * 0.42]
        if self.T >= 300:
            return [rem * 0.32, rem * 0.32, rem * 0.25]
        if self.T >= 90:
            return [rem * 0.45, rem * 0.40]
        return [max(12.0, rem * 0.85)]

    def run(self):
        durations = self.schedule_durations()
        round_idx = 0
        env = {**os.environ, 'VSA_STAGE': '1', 'VSA_CL': '18', 'VSA_CY': '2', 'VSA_CASC': '1', 'VSA_HB': '3',}

        temp_grid = [
            ('1.2', '0.05', '0.60', 0.12),
            ('1.6', '0.02', '0.55', 0.15),
            ('0.9', '0.08', '0.65', 0.08),
            ('1.4', '0.01', '0.50', 0.10)
        ]

        while True:
            elapsed = time.time() - self.t0
            if elapsed >= self.T - TIME_MARGIN_LOOP:
                break
            
            round_idx += 1
            if round_idx <= len(durations):
                round_sec = durations[round_idx - 1]
            else:
                rem = self.T - elapsed - TIME_MARGIN_EXIT
                if rem < 14.0:
                    break
                round_sec = min(35.0, rem * 0.70)

            round_sec = max(10.0, round_sec)
            hi, lo, rb, px_base = temp_grid[(round_idx - 1 + self.seed) % len(temp_grid)]
            
            donors = self.select_donors(round_idx, count=350)
            use_px = px_base if donors else 0.0
            
            inp_data = self.build_vsa4_input(self.best_uvals, donors)
            cmd = [
                self.vsa4_bin,
                f"{round_sec:.1f}",
                str(self.seed + round_idx * 1337),
                hi, lo, rb,
                str(self.best_n),
                "10"
            ]
            if donors:
                cmd.append(str(use_px))

            # Launch vsa4
            try:
                proc = subprocess.run(
                    cmd,
                    input=inp_data,
                    text=True,
                    capture_output=True,
                    env=env,
                    timeout=round_sec * 1.5 + 45.0
                )
                out_txt = proc.stdout or ""
            except subprocess.TimeoutExpired as te:
                out_txt = te.stdout or ""
                if isinstance(out_txt, bytes):
                    out_txt = out_txt.decode('utf-8', 'replace')
            except Exception:
                break

            # Parse candidate value-sets
            candidates = []
            for ln in out_txt.splitlines():
                if not ln.startswith('V '):
                    continue
                parts = ln.split()
                try:
                    c = int(parts[2])
                    vals = list(dict.fromkeys(int(x) for x in parts[3:]))
                except Exception:
                    continue
                if c < self.closest_c:
                    self.closest_c = c
                if c < self.best_n:
                    candidates.append((c, vals))

            # Sort best-first by predicted size
            candidates.sort(key=lambda itm: itm[0])
            round_improved = False

            for c_val, cand_vals in candidates:
                if time.time() - self.t0 > self.T - TIME_MARGIN_EXIT:
                    break
                if c_val >= self.best_n:
                    continue

                vset = set(cand_vals)
                shared = [v for v in self.best_uvals if v in vset]
                rest = [v for v in cand_vals if v not in set(shared)]
                ordered = shared + rest

                stoks = [
                    self.pid, self.L, len(self.starts), *self.starts,
                    len(self.tset), *sorted(self.tset),
                    len(ordered), *ordered, len(shared)
                ]

                sched_timeout = min(25.0, max(5.0, (self.T - (time.time() - self.t0) - TIME_MARGIN_EXIT) * 0.5))
                try:
                    sched_proc = subprocess.run(
                        [self.vsa_sched_bin, f"{sched_timeout:.1f}", str(self.seed + round_idx * 97 + 23), str(self.regs)],
                        input=' '.join(map(str, stoks)) + '\n',
                        text=True,
                        capture_output=True,
                        timeout=sched_timeout + 5.0
                    )
                    sched_out = sched_proc.stdout or ""
                except Exception:
                    continue

                for sln in sched_out.splitlines():
                    if sln.startswith('P ') and '|' in sln and 'BAD' not in sln:
                        t2 = sln.split('|', 1)[1].split()
                        if len(t2) % 4 != 0:
                            continue
                        candidate_prog = [
                            [t2[k], int(t2[k+1]), int(t2[k+2]), int(t2[k+3])]
                            for k in range(0, len(t2), 4)
                        ]
                        valid, new_uvs, _ = replay_program(self.starts, self.regs, self.L, candidate_prog, self.targets)
                        if valid and len(candidate_prog) < self.best_n:
                            old_best = self.best_n
                            self.best_n = len(candidate_prog)
                            self.best_prog = candidate_prog
                            self.emit_improvement(old_best, self.best_n, self.best_prog)
                            round_improved = True
                            
                            # Intensification updates
                            self.best_uvals = [v for v in dict.fromkeys(new_uvs) if v not in self.sset]
                            for v in self.best_uvals:
                                self.donor_freq[v] += 5
                            break
                if round_improved:
                    break

            if not round_improved and donors:
                # Mark a subset of donors as tabu for 1 round to enforce exploration in next restart
                for d in donors[:min(len(donors), 60)]:
                    self.donor_tabu[d] = round_idx + 1

        # Emit completion telemetry
        print(f"B {self.pid} {self.orig_n} {self.closest_c} {self.best_n}", flush=True)


def main():
    args = sys.argv[1:]
    t_budget = float(args[0]) if len(args) > 0 else 60.0
    seed = int(args[1]) if len(args) > 1 else 1
    workdir = Path(args[2]) if len(args) > 2 else Path('.')
    mode_1long = len(args) > 3 and args[3] == '1long'

    raw_tokens = sys.stdin.read().split()
    if not raw_tokens:
        return

    orchestrator = Orchestrator(t_budget, seed, workdir, mode_1long)
    orchestrator.parse_input(raw_tokens)
    orchestrator.run()


if __name__ == '__main__':
    main()
