#!/usr/bin/env python3
"""vsa5eng_v2 — hybrid orchestrator over the vsa4 (annealer) and vsa_sched (register allocator) binaries.

argv : vsa5eng_v2.py T seed workdir [1long]
stdin: P pid ns s.. nt t.. L R nprog (op a b c)*nprog [D nd d..] [E m (len (op a b c)*len)*m]
stdout:
  R pid oldlen newlen + newlen lines "op a b c"   (each strict improvement, replay-verified)
  B pid orig closest final                        (telemetry, vsa4eng-compatible)
  A pid len + len lines                           (elite archive, len <= best+3; VSA5_NO_ARCHIVE=1 disables)
stderr: diagnostics only.
"""
import sys
import os
import time
import math
import queue
import random
import threading
import subprocess
import zlib
from pathlib import Path

OPS = ('+', '-', '*', '/')


def log(*a):
    try:
        print('vsa5:', *a, file=sys.stderr, flush=True)
    except Exception:
        pass


def apply_op(op, x, y):
    if op == '+':
        return x + y
    if op == '-':
        return x - y
    if op == '*':
        return x * y
    if op == '/':
        if y and x % y == 0:
            return x // y
        return None
    return None


class Puzzle:
    def __init__(self, pid, starts, targets, L, regs):
        self.pid = pid
        self.starts = list(starts)
        self.ns = len(starts)
        self.sset = set(starts)
        self.targets = list(targets)
        self.tgts = sorted(set(targets))
        self.tset = set(targets)
        self.need = set(t for t in self.tgts if t not in self.sset)
        self.L = L
        self.regs = regs if regs > 0 else 48


def prod_replay(pz, prog):
    """Exact production (vsa4eng) replay: lenient, used only for the input program."""
    regs = pz.regs
    rg = (list(pz.starts) + [0] * max(0, regs - len(pz.starts)))[:regs]
    out = []
    try:
        for op, a, b, c in prog:
            va, vb = rg[a], rg[b]
            if op == '+':
                v = va + vb
            elif op == '-':
                v = va - vb
            elif op == '*':
                v = va * vb
            else:
                if vb == 0 or va % vb:
                    return None
                v = va // vb
            rg[c] = v
            out.append(v)
    except Exception:
        return None
    return out


def run_prog(pz, prog, strict=True):
    """Strict official-style replay. Returns produced values or None."""
    R = pz.regs
    L = pz.L
    rg = list(pz.starts[:R]) + [None] * max(0, R - len(pz.starts))
    out = []
    try:
        for ins in prog:
            if len(ins) != 4:
                return None
            op, a, b, d = ins
            if op not in OPS:
                return None
            if not (0 <= a < R and 0 <= b < R and 0 <= d < R):
                return None
            x, y = rg[a], rg[b]
            if x is None or y is None:
                return None
            v = apply_op(op, x, y)
            if v is None or v < 1 or v > L:
                return None
            rg[d] = v
            out.append(v)
    except Exception:
        return None
    if strict:
        got = set(out)
        for t in pz.need:
            if t not in got:
                return None
    return out


def dce(pz, prog, vals):
    """Backward liveness dead-code elimination (keeps first producer of each needed target)."""
    n = len(prog)
    first = {}
    for k, v in enumerate(vals):
        if v in pz.need and v not in first:
            first[v] = k
    mark = set(first.values())
    live = set()
    keep = [False] * n
    for k in range(n - 1, -1, -1):
        op, a, b, d = prog[k]
        if k in mark or d in live:
            keep[k] = True
            live.discard(d)
            live.add(a)
            live.add(b)
    return [prog[k] for k in range(n) if keep[k]]


def uvals_of(pz, vals):
    return [v for v in dict.fromkeys(vals) if v not in pz.sset and 1 <= v <= pz.L]


def parse_input(raw):
    if not raw or raw[0] != 'P':
        raise ValueError('bad header')
    pid = raw[1]
    i = 2
    ns = int(raw[i]); i += 1
    starts = [int(x) for x in raw[i:i + ns]]; i += ns
    nt = int(raw[i]); i += 1
    targets = [int(x) for x in raw[i:i + nt]]; i += nt
    L = int(raw[i]); regs = int(raw[i + 1]); nprog = int(raw[i + 2]); i += 3
    prog = []
    for _ in range(nprog):
        prog.append([raw[i], int(raw[i + 1]), int(raw[i + 2]), int(raw[i + 3])])
        i += 4
    donors = []
    elites = []
    while i < len(raw):
        tag = raw[i]
        try:
            if tag == 'D':
                nd = int(raw[i + 1])
                for x in raw[i + 2:i + 2 + nd]:
                    try:
                        donors.append(int(x))
                    except Exception:
                        pass
                i += 2 + nd
            elif tag == 'E':
                m = int(raw[i + 1]); i += 2
                for _ in range(m):
                    ln = int(raw[i]); i += 1
                    p = []
                    for _k in range(ln):
                        p.append([raw[i], int(raw[i + 1]), int(raw[i + 2]), int(raw[i + 3])])
                        i += 4
                    elites.append(p)
            else:
                break
        except Exception:
            break
    return Puzzle(pid, starts, targets, L, regs), prog, donors, elites


class Engine:
    def __init__(self, pz, T, seed, W, one_long, t0):
        self.pz = pz
        self.T = T
        self.seed = seed
        self.one_long = one_long
        self.t0 = t0
        self.hard_end = t0 + T - 15.0
        self.vsa4 = str(W / 'vsa4')
        self.vsa_sched = str(W / 'vsa_sched')
        self.rng = random.Random(seed * 1000003 + zlib.crc32(str(pz.pid).encode()))
        self.best_prog = None
        self.best_n = 1 << 30
        self.best_uv = []
        self.orig_n = 0
        self.closest_c = 1 << 30
        self.archive = {}          # frozenset(uvals) -> prog
        self.pool = {}             # value -> [score, uses, fails]
        self.seen = set()
        self.retry = []
        self.eq_budget = 6
        self.alt_ptr = 0
        self.proc = None
        self.round_donors = []
        self.st = {'rounds': 0, 'vlines': 0, 'sched': 0, 'sched_ok': 0, 'wins': 0, 'rescue': 0}

    # ---------------------------------------------------------------- time
    def left(self):
        return self.hard_end - time.time()

    # ---------------------------------------------------------------- donor pool
    def pool_add(self, vals, w):
        pz = self.pz
        for v in vals:
            if v in pz.sset or v in pz.tset or v < 1 or v > pz.L:
                continue
            e = self.pool.get(v)
            if e is None:
                self.pool[v] = [w, 0, 0]
            else:
                e[0] += w
        if len(self.pool) > 3000:
            items = sorted(self.pool.items(), key=lambda kv: -kv[1][0])[:2000]
            self.pool = dict(items)

    def pick_donors(self, exclude, mode, cap):
        if mode == 'none' or not self.pool:
            return []
        cands = []
        for v, e in self.pool.items():
            if v in exclude:
                continue
            w = max(1e-3, e[0]) * (0.6 ** e[2])
            cands.append((v, w))
        if not cands:
            return []
        if mode == 'top':
            cands.sort(key=lambda x: -x[1])
            return [v for v, _ in cands[:cap]]
        keyed = []
        for v, w in cands:
            u = self.rng.random() or 1e-12
            keyed.append((-math.log(u) / w, v))
        keyed.sort()
        return [v for _, v in keyed[:cap]]

    # ---------------------------------------------------------------- archive
    def archive_add(self, prog, vals):
        key = frozenset(uvals_of(self.pz, vals))
        old = self.archive.get(key)
        if old is None or len(prog) < len(old):
            self.archive[key] = [list(x) for x in prog]
        if len(self.archive) > 24:
            items = sorted(self.archive.items(), key=lambda kv: len(kv[1]))[:24]
            self.archive = dict(items)

    def alternates(self):
        bs = set(self.best_uv)
        out = []
        for key, p in self.archive.items():
            if len(p) > self.best_n + 3 or not key:
                continue
            un = len(bs | key)
            j = len(bs & key) / un if un else 1.0
            if j < 0.85:
                out.append((len(p), p))
        out.sort(key=lambda x: x[0])
        return [p for _, p in out]

    # ---------------------------------------------------------------- emission
    def set_best(self, prog, vals):
        self.best_prog = [list(x) for x in prog]
        self.best_n = len(prog)
        self.best_uv = uvals_of(self.pz, vals)

    def emit(self, prog, src=''):
        """Verify + DCE; archive; print R if strictly shorter. Returns True on win."""
        vals = run_prog(self.pz, prog, True)
        if vals is None:
            return False
        p2 = dce(self.pz, prog, vals)
        if len(p2) < len(prog):
            v2 = run_prog(self.pz, p2, True)
            if v2 is not None:
                prog, vals = p2, v2
        self.archive_add(prog, vals)
        if len(prog) >= self.best_n:
            return False
        pid = self.pz.pid
        lines = [f'R {pid} {self.best_n} {len(prog)}']
        for ins in prog:
            lines.append(f'{ins[0]} {ins[1]} {ins[2]} {ins[3]}')
        try:
            sys.stdout.write('\n'.join(lines) + '\n')
            sys.stdout.flush()
        except Exception:
            pass
        old_uv = self.best_uv
        self.set_best(prog, vals)
        newset = set(self.best_uv)
        # replaced intermediates become donors (the chain rewrote itself)
        self.pool_add([v for v in old_uv if v not in newset], 2.5)
        # credit the donors that made it into the new best
        for v in self.round_donors:
            if v in newset and v in self.pool:
                self.pool[v][0] += 2.0
                self.pool[v][2] = 0
        self.st['wins'] += 1
        log(f'{pid} win {src} -> {self.best_n} at {time.time() - self.t0:.0f}s')
        return True

    # ---------------------------------------------------------------- scheduling
    def sched(self, vals, sseed, secs, hint=True):
        rem = self.left() - 2.0
        if rem < 2.0:
            return 'time', []
        secs = min(secs, max(0.5, rem / 2.0))
        pz = self.pz
        vset = set(vals)
        shared = [v for v in self.best_uv if v in vset] if hint else []
        sh = set(shared)
        ordered = shared + [v for v in vals if v not in sh]
        toks = [pz.pid, pz.L, pz.ns, *pz.starts, len(pz.tgts), *pz.tgts, len(ordered), *ordered, len(shared)]
        self.st['sched'] += 1
        try:
            r = subprocess.run([self.vsa_sched, f'{secs:.1f}', str(sseed), str(pz.regs)],
                               input=' '.join(map(str, toks)) + '\n', text=True,
                               capture_output=True, errors='replace',
                               timeout=max(1.0, min(secs * 1.5 + 5.0, rem)))
            out = r.stdout or ''
        except subprocess.TimeoutExpired as te:
            out = te.stdout or ''
            if isinstance(out, bytes):
                out = out.decode('utf-8', 'replace')
        except Exception:
            return 'err', []
        progs = []
        failed = False
        for ln in out.splitlines():
            try:
                if ln.startswith('P ') and '|' in ln and 'BAD' not in ln:
                    t2 = ln.split('|', 1)[1].split()
                    if len(t2) % 4 or not t2:
                        continue
                    progs.append([[t2[k], int(t2[k + 1]), int(t2[k + 2]), int(t2[k + 3])]
                                  for k in range(0, len(t2), 4)])
                elif ln.startswith('F '):
                    failed = True
            except Exception:
                continue
        if progs:
            self.st['sched_ok'] += 1
            return 'ok', progs
        return ('fail' if failed else 'err'), []

    def on_V(self, ln, rseed):
        pts = ln.split()
        try:
            c = int(pts[2])
            vals = list(dict.fromkeys(int(x) for x in pts[3:]))
        except Exception:
            return
        pz = self.pz
        vals = [v for v in vals if 1 <= v <= pz.L and v not in pz.sset]
        if not vals:
            return
        self.st['vlines'] += 1
        if c < self.closest_c:
            self.closest_c = c
        if c <= self.best_n + 2:
            bs = set(self.best_uv)
            self.pool_add([v for v in vals if v not in bs], 0.25)
        key = hash(tuple(sorted(vals)))
        if c < self.best_n:
            if key in self.seen:
                return
            self.seen.add(key)
            st, progs = self.sched(vals, rseed + 17 + len(self.seen), 12.0, True)
            won = False
            for p in sorted(progs, key=len):
                if self.emit(p, 'V'):
                    won = True
            if not won and len(self.retry) < 24:
                self.retry.append((c, vals))
        elif c == self.best_n and self.eq_budget > 0 and key not in self.seen and self.left() > 30:
            self.seen.add(key)
            self.eq_budget -= 1
            st, progs = self.sched(vals, rseed + 31 + len(self.seen), 3.0, True)
            for p in progs:
                vv = run_prog(pz, p, True)
                if vv is not None:
                    self.archive_add(p, vv)
                    bs = set(self.best_uv)
                    self.pool_add([v for v in uvals_of(pz, vv) if v not in bs], 1.5)
                    self.emit(p, 'eq')  # only prints if DCE made it shorter

    def retry_pass(self, rseed, maxn=3):
        items = sorted([r for r in self.retry if r[0] < self.best_n], key=lambda r: r[0])
        self.retry = items[maxn:]
        for k, (c, vals) in enumerate(items[:maxn]):
            if self.left() < 25 or c >= self.best_n:
                break
            for hint in (False, True):
                if self.left() < 20:
                    break
                st, progs = self.sched(vals, rseed + 7777 + 13 * k + (1 if hint else 0),
                                       min(20.0, self.left() / 4.0), hint)
                won = False
                for p in sorted(progs, key=len):
                    if self.emit(p, 'rescue'):
                        won = True
                        self.st['rescue'] += 1
                if won or progs:
                    break

    # ---------------------------------------------------------------- vsa4 rounds
    def build_inp(self, uv, donors):
        pz = self.pz
        tk = [pz.pid, pz.L, pz.ns, *pz.starts, len(pz.tgts), *pz.tgts, len(uv), *uv]
        if donors:
            tk.extend([len(donors), *donors])
        return ' '.join(map(str, tk)) + '\n'

    def plan(self):
        T = self.T
        U = max(0.0, T - 30.0)
        if self.one_long and T >= 300:
            return [T * 0.88]
        if T >= 1200:
            return [U * 0.5, U * 0.5]
        if T >= 300:
            return [U / 3.0, U / 3.0]
        return [max(20.0, T / 2.0)]

    def next_secs(self, ri, plan):
        avail = self.left() - 10.0
        if avail < 15.0:
            return None
        if ri <= len(plan):
            s = min(plan[ri - 1], avail)
        else:
            s = min(self.T / 3.0, max(20.0, avail / 2.0), avail)
        return s if s >= 15.0 else None

    def make_round(self, ri, stale):
        grid = [('1.2', '0.05', '0.60'), ('1.6', '0.02', '0.55'), ('0.9', '0.08', '0.65')]
        hi, lo, rb = grid[(ri - 1 + self.seed) % 3]
        if ri % 4 == 0:
            hi, lo, rb = '1.4', '0.01', '0.55'
        start_prog = self.best_prog
        dmode, tag = 'top', 'intensify'
        if ri > 1 and stale > 0:
            alts = self.alternates()
            if alts and stale % 2 == 1:
                start_prog = alts[self.alt_ptr % len(alts)]
                self.alt_ptr += 1
                dmode, tag = 'top', 'alt-basin'
            elif stale % 3 == 0:
                dmode, tag = 'none', 'pure'
            else:
                dmode, tag = 'sample', 'diversify'
        vals = run_prog(self.pz, start_prog, False) or prod_replay(self.pz, start_prog)
        start_uv = uvals_of(self.pz, vals) if vals else list(self.best_uv)
        excl = set(start_uv) | self.pz.sset | self.pz.tset
        cap = 500 if dmode == 'top' else 300
        donors = self.pick_donors(excl, dmode, cap)
        px = (0.12 + 0.04 * min(stale, 3)) if donors else 0.0
        rseed = self.seed + ri * 97 + stale * 7919
        return dict(hi=hi, lo=lo, rb=rb, uv=start_uv, donors=donors, px=px,
                    rseed=rseed, tag=tag, start_len=len(start_prog))

    def run_round(self, ctx, secs):
        self.st['rounds'] += 1
        self.round_donors = ctx['donors']
        inp = self.build_inp(ctx['uv'], ctx['donors'])
        cmd = [self.vsa4, f'{secs:.1f}', str(ctx['rseed']), ctx['hi'], ctx['lo'], ctx['rb'],
               str(self.best_n), '10']
        if ctx['donors']:
            cmd.append(f"{ctx['px']:.3f}")
        env = {**os.environ, 'VSA_STAGE': '1', 'VSA_CL': '18', 'VSA_CY': '2', 'VSA_CASC': '1', 'VSA_HB': '3',}
        log(f"{self.pz.pid} round {self.st['rounds']} {ctx['tag']} secs={secs:.0f} start={ctx['start_len']} "
            f"best={self.best_n} donors={len(ctx['donors'])} px={ctx['px']:.2f}")
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True, errors='replace', env=env)
        except Exception as e:
            log('vsa4 spawn failed', e)
            return
        self.proc = proc
        try:
            proc.stdin.write(inp)
            proc.stdin.close()
        except Exception:
            pass
        q = queue.Queue()

        def reader():
            try:
                for ln in proc.stdout:
                    q.put(ln)
            except Exception:
                pass
            finally:
                q.put(None)

        th = threading.Thread(target=reader, daemon=True)
        th.start()
        start = time.time()
        kill_at = min(start + secs * 1.5 + 60.0, self.hard_end - 6.0)
        eof = False
        while True:
            now = time.time()
            if now >= kill_at:
                break
            try:
                ln = q.get(timeout=min(0.5, max(0.05, kill_at - now)))
            except queue.Empty:
                continue
            if ln is None:
                eof = True
                break
            if ln.startswith('V '):
                try:
                    self.on_V(ln, ctx['rseed'])
                except Exception as e:
                    log('V handler error', e)
        if not eof:
            self.kill()
            for _ in range(6):  # drain buffered lines after kill
                try:
                    ln = q.get(timeout=0.5)
                except queue.Empty:
                    continue
                if ln is None:
                    break
                if ln.startswith('V ') and self.left() > 8:
                    try:
                        self.on_V(ln, ctx['rseed'])
                    except Exception:
                        pass
        try:
            proc.wait(timeout=5)
        except Exception:
            self.kill()
        self.proc = None

    def kill(self):
        p = self.proc
        if p is None:
            return
        try:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=5)
        except Exception:
            pass

    def post_round(self, improved):
        if not improved:
            for v in self.round_donors:
                e = self.pool.get(v)
                if e is not None:
                    e[2] += 1
                    e[1] += 1
        else:
            for v in self.round_donors:
                e = self.pool.get(v)
                if e is not None:
                    e[1] += 1
        self.round_donors = []

    def run(self):
        plan = self.plan()
        ri, stale = 0, 0
        while True:
            ri += 1
            secs = self.next_secs(ri, plan)
            if secs is None:
                break
            ctx = self.make_round(ri, stale)
            b0 = self.best_n
            self.run_round(ctx, secs)
            improved = self.best_n < b0
            self.post_round(improved)
            stale = 0 if improved else stale + 1
            if self.left() > 25 and self.retry:
                self.retry_pass(ctx['rseed'])
            if self.left() < 25:
                break

    def finalize(self):
        pz = self.pz
        out = [f'B {pz.pid} {self.orig_n} {min(self.closest_c, self.orig_n)} {self.best_n}']
        if not os.environ.get('VSA5_NO_ARCHIVE'):
            items = sorted(self.archive.values(), key=len)
            k = 0
            for p in items:
                if len(p) > self.best_n + 3 or k >= 8:
                    break
                out.append(f'A {pz.pid} {len(p)}')
                for ins in p:
                    out.append(f'{ins[0]} {ins[1]} {ins[2]} {ins[3]}')
                k += 1
        try:
            sys.stdout.write('\n'.join(out) + '\n')
            sys.stdout.flush()
        except Exception:
            pass
        s = self.st
        log(f"X {pz.pid} rounds={s['rounds']} vlines={s['vlines']} sched={s['sched']} ok={s['sched_ok']} "
            f"wins={s['wins']} rescue={s['rescue']} pool={len(self.pool)} archive={len(self.archive)} "
            f"t={time.time() - self.t0:.0f}s")


def main():
    t0 = time.time()
    args = sys.argv[1:]
    try:
        T = float(args[0]) if args else 60.0
    except Exception:
        T = 60.0
    try:
        seed = int(args[1]) if len(args) > 1 else 1
    except Exception:
        seed = 1
    W = Path(args[2]) if len(args) > 2 else Path('.')
    one_long = len(args) > 3 and args[3] == '1long'

    raw = sys.stdin.read().split()
    try:
        pz, prog, donorsD, elites = parse_input(raw)
    except Exception as e:
        log('bad input', e)
        return

    if not (os.path.exists(str(W / 'vsa4')) and os.path.exists(str(W / 'vsa_sched'))):
        print(f'vsa4eng: BINARY MISSING in {W}', file=sys.stderr, flush=True)
        sys.exit(1)

    eng = Engine(pz, T, seed, W, one_long, t0)
    eng.orig_n = len(prog)
    eng.closest_c = len(prog)

    base_vals = prod_replay(pz, prog)
    strict_vals = run_prog(pz, prog, True)
    if base_vals is not None:
        eng.best_prog = [list(x) for x in prog]
        eng.best_n = len(prog)
        eng.best_uv = uvals_of(pz, base_vals)
        if strict_vals is not None:
            eng.archive_add(prog, strict_vals)
            eng.emit(prog, 'dce-input')   # prints only if DCE shortened it

    # elite chaining: valid elites -> archive, donors, and immediate wins if shorter
    elite_valid = 0
    for ep in elites:
        try:
            vv = run_prog(pz, ep, True)
        except Exception:
            vv = None
        if vv is None:
            continue
        elite_valid += 1
        if eng.best_prog is None:
            eng.set_best(ep, vv)
            eng.archive_add(ep, vv)
            continue
        eng.emit(ep, 'elite')
    if eng.best_prog is None:
        return  # same as production: nothing valid to start from

    bs = set(eng.best_uv)
    for ep in elites:
        vv = run_prog(pz, ep, True)
        if vv is not None:
            eng.pool_add([v for v in uvals_of(pz, vv) if v not in bs], 3.0)
    eng.pool_add([d for d in donorsD if d <= pz.L and d not in bs], 1.0)
    log(f'{pz.pid} start len={eng.best_n} orig={eng.orig_n} elites={elite_valid}/{len(elites)} '
        f'pool={len(eng.pool)} T={T:.0f} mode={"1long" if one_long else "rounds"}')

    try:
        eng.run()
    except Exception as e:
        log('engine error', repr(e))
    finally:
        eng.kill()
        eng.finalize()


if __name__ == '__main__':
    main()
