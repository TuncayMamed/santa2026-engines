#!/usr/bin/env python3
"""vsa5eng — length-aware value-DAG ruin&recreate annealer (pure Python, stdlib only).

argv : vsa5eng.py T seed [workdir] [mode]          (same positional interface as vsa4eng.py)
stdin: P pid ns s1..sns nt t1..tnt L R nprog (op a b c)*nprog
       [D nd d1..dnd]                               optional donor values (hints)
       [E m (len (op a b c)*len)*m]                 optional elite programs (chained state)
stdout:
       R pid oldlen newlen   + newlen lines "op a b c"   every strict improvement (replay-verified)
       A pid len             + len lines                  elite archive at exit (len <= best+3)
       B pid orig closest final                           telemetry (vsa4-compatible)
       X pid iters accepts pool                           extra telemetry
"""
import math
import random
import sys
import time
from heapq import heapify, heappop, heappush


class Abort(Exception):
    pass


class Puzzle:
    __slots__ = ("pid", "starts", "S", "targets", "need", "needset", "L", "R")

    def __init__(self, pid, starts, targets, L, R):
        self.pid = pid
        self.starts = list(starts)
        self.S = set(starts)
        self.targets = sorted(set(targets))
        self.need = [t for t in self.targets if t not in self.S]
        self.needset = set(self.need)
        self.L = L
        self.R = R

    def replay(self, prog):
        """Official semantics; returns list of produced values or None."""
        if not isinstance(prog, list) or len(prog) > 4096:
            return None
        regs = list(self.starts) + [None] * max(0, self.R - len(self.starts))
        need = set(self.needset)
        out = []
        for ins in prog:
            if len(ins) != 4:
                return None
            op, i, j, d = ins
            if not (0 <= i < self.R and 0 <= j < self.R and 0 <= d < self.R):
                return None
            a, b = regs[i], regs[j]
            if a is None or b is None:
                return None
            v = apply_op(op, a, b)
            if v is None or v < 1 or v > self.L:
                return None
            regs[d] = v
            need.discard(v)
            out.append(v)
        return out if not need else None


def apply_op(op, x, y):
    if op == "+":
        return x + y
    if op == "-":
        return x - y
    if op == "*":
        return x * y
    if op == "/" and y and x % y == 0:
        return x // y
    return None


def closure(pz, node, roots):
    """Ancestor closure of roots inside node (dead-code elimination). None if a root is underivable."""
    keep = {}
    S = pz.S
    stack = [r for r in roots if r not in S]
    while stack:
        v = stack.pop()
        if v in keep or v in S:
            continue
        d = node.get(v)
        if d is None:
            return None
        keep[v] = d
        stack.append(d[1])
        stack.append(d[2])
    return keep


def prog_to_node(pz, prog):
    regs = list(pz.starts) + [None] * max(0, pz.R - len(pz.starts))
    node = {}
    for op, i, j, d in prog:
        a, b = regs[i], regs[j]
        if a is None or b is None:
            return None
        v = apply_op(op, a, b)
        if v is None or v < 1 or v > pz.L:
            return None
        regs[d] = v
        if v not in pz.S and v not in node:
            node[v] = (op, a, b)
    return closure(pz, node, pz.need)


def topo(pz, node):
    idx = {v: i for i, v in enumerate(node)}
    pend, cons = {}, {}
    for v, (op, x, y) in node.items():
        k = 0
        for d in ((x,) if x == y else (x, y)):
            if d in node:
                k += 1
                cons.setdefault(d, []).append(v)
            elif d not in pz.S:
                return None
        pend[v] = k
    heap = [(idx[v], v) for v, k in pend.items() if k == 0]
    heapify(heap)
    out = []
    while heap:
        _, v = heappop(heap)
        out.append(v)
        for c in cons.get(v, ()):
            pend[c] -= 1
            if pend[c] == 0:
                heappush(heap, (idx[c], c))
    return out if len(out) == len(node) else None


def _init_regs(pz, uses):
    reg, free = {}, []
    for i, s in enumerate(pz.starts):
        if uses.get(s, 0) > 0 and s not in reg:
            reg[s] = i
        else:
            free.append(i)
    free.extend(range(len(pz.starts), pz.R))
    free.sort(reverse=True)
    return reg, free


def _emit(pz, node, order, uses):
    left = dict(uses)
    reg, free = _init_regs(pz, uses)
    prog = []
    for v in order:
        op, x, y = node[v]
        rx, ry = reg.get(x), reg.get(y)
        if rx is None or ry is None:
            return None
        left[x] -= 1
        if left[x] == 0:
            free.append(reg.pop(x))
        if y != x:
            left[y] -= 1
            if left[y] == 0:
                free.append(reg.pop(y))
        if not free:
            return None
        rd = free.pop()
        prog.append([op, rx, ry, rd])
        if left.get(v, 0) > 0:
            reg[v] = rd
        else:
            free.append(rd)
    return prog


def _list_sched(pz, node, uses, rng):
    left = dict(uses)
    reg, free = _init_regs(pz, uses)
    pend, cons = {}, {}
    for v, (op, x, y) in node.items():
        k = 0
        for d in ((x,) if x == y else (x, y)):
            if d in node:
                k += 1
                cons.setdefault(d, []).append(v)
        pend[v] = k
    ready = [v for v, k in pend.items() if k == 0]
    prog = []
    while ready:
        nf = len(free)
        bi, bk = -1, None
        for idx, v in enumerate(ready):
            op, x, y = node[v]
            dy = (1 if left[x] == 1 else 0) + (1 if (y != x and left[y] == 1) else 0)
            if dy == 0 and nf == 0:
                continue
            s = (1 if left.get(v, 0) > 0 else 0) - dy
            key = (s, rng.random() if rng is not None else idx)
            if bk is None or key < bk:
                bk, bi = key, idx
        if bi < 0:
            return None
        v = ready[bi]
        ready[bi] = ready[-1]
        ready.pop()
        op, x, y = node[v]
        rx, ry = reg[x], reg[y]
        left[x] -= 1
        if left[x] == 0:
            free.append(reg.pop(x))
        if y != x:
            left[y] -= 1
            if left[y] == 0:
                free.append(reg.pop(y))
        rd = free.pop()
        prog.append([op, rx, ry, rd])
        if left.get(v, 0) > 0:
            reg[v] = rd
        else:
            free.append(rd)
        for c in cons.get(v, ()):
            pend[c] -= 1
            if pend[c] == 0:
                ready.append(c)
    return prog if len(prog) == len(node) else None


def schedule(pz, node, rng=None, tries=3):
    """Exact-length program for a DAG under the register limit, or None."""
    if not node:
        return []
    order = topo(pz, node)
    if order is None:
        return None
    uses = {}
    for v, (op, x, y) in node.items():
        uses[x] = uses.get(x, 0) + 1
        if y != x:
            uses[y] = uses.get(y, 0) + 1
    pr = _emit(pz, node, order, uses)
    if pr is not None:
        return pr
    pr = _list_sched(pz, node, uses, None)
    if pr is not None:
        return pr
    if rng is not None:
        for _ in range(tries):
            pr = _list_sched(pz, node, uses, rng)
            if pr is not None:
                return pr
    return None


# ---------------------------------------------------------------- compaction (fair evaluation of rebuilds)
def _find_alt(t, A, Al, excl, L):
    for a in Al:
        if a in excl:
            continue
        b = t - a
        if b in A and b not in excl:
            return ("+", a, b)
        b = t + a
        if b <= L and b in A and b not in excl:
            return ("-", b, a)
        if t % a == 0:
            b = t // a
            if b in A and b not in excl:
                return ("*", a, b)
        b = t * a
        if b <= L and b in A and b not in excl:
            return ("/", b, a)
    return None


def _desc(c, cons):
    seen = {c}
    st = [c]
    while st:
        u = st.pop()
        for w in cons.get(u, ()):
            if w not in seen:
                seen.add(w)
                st.append(w)
    return seen


def _unlink(cons, c, d):
    s = cons.get(d[1])
    if s is not None:
        s.discard(c)
    s = cons.get(d[2])
    if s is not None:
        s.discard(c)


def _link(cons, c, d):
    cons.setdefault(d[1], set()).add(c)
    cons.setdefault(d[2], set()).add(c)


def compact(pz, node, rng, passes=2):
    """Remove intermediates whose consumers can be re-derived in one step without them."""
    node = dict(node)
    L = pz.L
    for _ in range(passes):
        cons = {}
        for v, d in node.items():
            _link(cons, v, d)
        changed = False
        cand = [v for v in node if v not in pz.needset]
        rng.shuffle(cand)
        for v in cand:
            if v not in node:
                continue
            cs = [c for c in cons.get(v, ()) if c in node]
            if cs:
                A = set(pz.S)
                A.update(node)
                A.discard(v)
                Al = list(A)
                rng.shuffle(Al)
                undo = []
                ok = True
                for c in cs:
                    excl = _desc(c, cons)
                    excl.add(v)
                    opt = _find_alt(c, A, Al, excl, L)
                    if opt is None:
                        ok = False
                        break
                    old = node[c]
                    undo.append((c, old))
                    _unlink(cons, c, old)
                    node[c] = opt
                    _link(cons, c, opt)
                if not ok:
                    for c, old in reversed(undo):
                        _unlink(cons, c, node[c])
                        node[c] = old
                        _link(cons, c, old)
                    continue
            d = node.pop(v)
            _unlink(cons, v, d)
            changed = True
        node = closure(pz, node, pz.need)
        if node is None:
            return None
        if not changed:
            break
    return node


# ---------------------------------------------------------------- constructive repair
class Builder:
    def __init__(self, pz, node, rng, hints, tabu, cap, temp, order, two_depth):
        self.pz = pz
        self.L = pz.L
        self.rng = rng
        self.node = dict(node)
        self.A = set(pz.S)
        self.A.update(self.node)
        self.Al = list(self.A)
        self.hints = hints
        self.hintl = [h for h in hints if h not in self.A] if hints else []
        self.tabu = tabu
        self.cap = cap
        self.temp = temp
        self.order = order
        self.two_depth = two_depth
        self.amax = max(self.Al) if self.Al else 2
        self._ec = {}

    def add(self, v, op, x, y):
        if v in self.A:
            return
        if v < 1 or v > self.L:
            raise Abort()
        self.node[v] = (op, x, y)
        self.A.add(v)
        self.Al.append(v)
        if v > self.amax:
            self.amax = v
        if len(self.node) > self.cap:
            raise Abort()

    def one_step(self, t, limit):
        A, L, res = self.A, self.L, []
        Al = self.Al
        if limit > 1 and len(Al) > 1:
            s = self.rng.randrange(len(Al))
            seq = Al[s:] + Al[:s]
        else:
            seq = Al
        for a in seq:
            b = t - a
            if b in A:
                res.append(("+", a, b))
            b = t + a
            if b <= L and b in A:
                res.append(("-", b, a))
            if t % a == 0:
                b = t // a
                if b in A:
                    res.append(("*", a, b))
            b = t * a
            if b <= L and b in A:
                res.append(("/", b, a))
            if len(res) >= limit:
                break
        return res

    def two_step(self, t, want=4, budget=240):
        A, L, rng, tabu, hints = self.A, self.L, self.rng, self.tabu, self.hints
        Al = self.Al
        cs = Al if len(Al) <= 120 else rng.sample(Al, 120)
        cands = []
        for c in cs:
            v = t - c
            if v >= 1:
                cands.append((v, "+", v, c))
            v = t + c
            if v <= L:
                cands.append((v, "-", v, c))
            v = c - t
            if v >= 1:
                cands.append((v, "-", c, v))
            if t % c == 0:
                cands.append((t // c, "*", t // c, c))
            v = t * c
            if v <= L:
                cands.append((v, "/", v, c))
        if t % 2 == 0:
            cands.append((t // 2, "+", t // 2, t // 2))
        s = math.isqrt(t)
        if s * s == t:
            cands.append((s, "*", s, s))
        pri = [x for x in cands if x[0] in hints]
        rest = [x for x in cands if x[0] not in hints]
        rng.shuffle(pri)
        rng.shuffle(rest)
        found, seen, checked = [], set(), 0
        for cand in pri + rest:
            v = cand[0]
            if v in seen or v in A or v in tabu or v == t or v < 1 or v > L:
                continue
            seen.add(v)
            checked += 1
            o = self.one_step(v, 2)
            if o:
                found.append((cand, rng.choice(o)))
                if len(found) >= want:
                    break
            if checked >= budget:
                break
        if not found:
            return None
        hv = [f for f in found if f[0][0] in hints]
        if hv and rng.random() < 0.7:
            return rng.choice(hv)
        return rng.choice(found)

    def est(self, g):
        r = self._ec.get(g)
        if r is None:
            if g in self.A:
                r = 0.0
            elif g in self.tabu:
                r = -1.0
            elif self.one_step(g, 1):
                r = 1.0
            elif g <= self.amax:
                r = 2.0
            else:
                r = 2.0 + 0.6 * (math.log2(g) - math.log2(max(2, self.amax)))
            self._ec[g] = r
        return None if r < 0 else r

    def decomp(self, t):
        rng, L = self.rng, self.L
        self._ec = {}
        below = sorted(a for a in self.Al if 1 < a < t)
        raw = []
        if below:
            picks = set(below[-3:])
            for _ in range(min(3, len(below))):
                picks.add(rng.choice(below))
            for c in picks:
                raw.append(("+", c, t - c, (t - c,), 0.0))
            divs = [c for c in below if t % c == 0]
            for c in divs[-6:]:
                g = t // c
                if g > 1:
                    raw.append(("*", c, g, (g,), 0.0))
            rp = set(below[-4:])
            for _ in range(min(4, len(below))):
                rp.add(rng.choice(below))
            for c in rp:
                q, r = divmod(t, c)
                if q >= 2 and r >= 1:
                    m = q * c
                    raw.append(("+", m, r, (m, r), 0.0))
                    m2 = m + c
                    if m2 <= L:
                        raw.append(("-", m2, m2 - t, (m2, m2 - t), 0.0))
        if t % 2 == 0:
            h = t // 2
            raw.append(("+", h, h, (h,), 0.0))
        s = math.isqrt(t)
        if s > 1 and s * s == t:
            raw.append(("*", s, s, (s,), 0.0))
        if self.hintl:
            hs = self.hintl if len(self.hintl) <= 40 else rng.sample(self.hintl, 40)
            for h in hs:
                if h <= 1 or h in self.A or h == t or h in self.tabu:
                    continue
                if h < t:
                    raw.append(("+", h, t - h, (h, t - h), 0.7))
                    if t % h == 0:
                        raw.append(("*", h, t // h, (h, t // h), 0.7))
                elif h <= L:
                    raw.append(("-", h, h - t, (h, h - t), 0.7))
        cands = []
        for op, x, y, subs, bonus in raw:
            e, ok = 0.0, True
            for g in set(subs):
                if g < 1 or g > L or g == t:
                    ok = False
                    break
                eg = self.est(g)
                if eg is None:
                    ok = False
                    break
                e += eg
            if ok:
                cands.append((max(0.05, e - bonus), op, x, y, subs))
        return cands

    def reach(self, t, depth):
        if t in self.A:
            return
        if depth > 36:
            raise Abort()
        o = self.one_step(t, 4)
        if o:
            op, x, y = self.rng.choice(o)
            self.add(t, op, x, y)
            return
        if depth <= self.two_depth:
            r = self.two_step(t)
            if r is not None:
                (v, op, x, y), (vop, vx, vy) = r
                self.add(v, vop, vx, vy)
                self.add(t, op, x, y)
                return
        cands = self.decomp(t)
        if not cands:
            raise Abort()
        emin = min(c[0] for c in cands)
        ws = [math.exp(-(c[0] - emin) / self.temp) for c in cands]
        r = self.rng.random() * sum(ws)
        pick = cands[-1]
        for w, c in zip(ws, cands):
            r -= w
            if r <= 0:
                pick = c
                break
        _, op, x, y, subs = pick
        for g in sorted(set(subs)):
            self.reach(g, depth + 1)
        if t in self.A:
            return
        if x not in self.A or y not in self.A or apply_op(op, x, y) != t:
            raise Abort()
        self.add(t, op, x, y)

    def _sweep_new(self, pend, new):
        A, L = self.A, self.L
        rest = []
        for t in pend:
            if t in A:
                continue
            done = False
            k = 0
            while k < len(new) and not done:
                v = new[k]
                k += 1
                a = t - v
                if a >= 1 and a in A:
                    self.add(t, "+", v, a)
                    done = True
                    break
                a = v - t
                if a >= 1 and a in A:
                    self.add(t, "-", v, a)
                    done = True
                    break
                a = t + v
                if a <= L and a in A:
                    self.add(t, "-", a, v)
                    done = True
                    break
                if t % v == 0 and (t // v) in A:
                    self.add(t, "*", v, t // v)
                    done = True
                    break
                if v % t == 0 and (v // t) in A:
                    self.add(t, "/", v, v // t)
                    done = True
                    break
                a = t * v
                if a <= L and a in A:
                    self.add(t, "/", a, v)
                    done = True
                    break
            if done:
                new.append(t)
            else:
                rest.append(t)
        return rest

    def repair(self, targets):
        rng = self.rng
        pend = []
        for t in targets:
            if t in self.A:
                continue
            o = self.one_step(t, 3)
            if o:
                op, x, y = rng.choice(o)
                self.add(t, op, x, y)
            else:
                pend.append(t)
        while pend:
            if self.order == "asc":
                i = min(range(len(pend)), key=pend.__getitem__)
            elif self.order == "desc":
                i = max(range(len(pend)), key=pend.__getitem__)
            else:
                i = rng.randrange(len(pend))
            t = pend[i]
            pend[i] = pend[-1]
            pend.pop()
            if t in self.A:
                continue
            n0 = len(self.Al)
            self.reach(t, 0)
            new = self.Al[n0:]
            if new and pend:
                pend = self._sweep_new(pend, list(new))


# ---------------------------------------------------------------- annealer
class Engine:
    POOL_CAP = 16

    def __init__(self, pz, base, elites, donors, seed, T):
        self.pz = pz
        self.rng = random.Random(seed)
        self.t0 = time.time()
        self.T = T
        self.orig = len(base)
        self.best_n = len(base)
        self.best_prog = base
        self.closest = len(base)
        self.donors = set(d for d in donors if 1 <= d <= pz.L and d not in pz.S)
        self.pool = []
        self._pv = None
        self.kick = False
        self.iters = 0
        self.accepts = 0
        self.cur = None
        self.cur_c = None
        self.cur_vals = None
        self.init = []
        for pr in [base] + list(elites):
            if pz.replay(pr) is None:
                continue
            nd = prog_to_node(pz, pr)
            if nd is None:
                continue
            sp = schedule(pz, nd, self.rng)
            if sp is not None and len(sp) <= len(pr) and pz.replay(sp) is not None:
                self.init.append((len(sp), nd, sp))
            else:
                self.init.append((len(pr), nd, pr))

    # -- output
    def _emit(self, prog):
        if len(prog) >= self.best_n or self.pz.replay(prog) is None:
            return
        out = ["R %s %d %d" % (self.pz.pid, self.best_n, len(prog))]
        out += ["%s %d %d %d" % tuple(ins) for ins in prog]
        sys.stdout.write("\n".join(out) + "\n")
        sys.stdout.flush()
        self.best_n = len(prog)
        self.best_prog = prog

    def report(self):
        pid = self.pz.pid
        lines = []
        seen = set()
        ents = sorted(self.pool, key=lambda e: e[0])
        progs = [self.best_prog] + [e[3] for e in ents]
        for pr in progs:
            if len(pr) > self.best_n + 3:
                continue
            key = tuple(tuple(i) for i in pr)
            if key in seen or self.pz.replay(pr) is None:
                continue
            seen.add(key)
            lines.append("A %s %d" % (pid, len(pr)))
            lines += ["%s %d %d %d" % tuple(ins) for ins in pr]
            if len(seen) >= 12:
                break
        lines.append("B %s %d %d %d" % (pid, self.orig, min(self.closest, self.best_n), self.best_n))
        lines.append("X %s %d %d %d" % (pid, self.iters, self.accepts, len(self.pool)))
        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()

    # -- elite pool
    @staticmethod
    def _jac(a, b):
        u = len(a | b)
        return len(a & b) / u if u else 1.0

    def _poolvals(self):
        if self._pv is None:
            s = set()
            for e in self.pool:
                s.update(e[1])
            self._pv = s
        return self._pv

    def _pool_add(self, c, nd, prog):
        vals = frozenset(nd)
        for e in self.pool:
            if e[2] == vals:
                if c < e[0]:
                    e[0], e[1], e[3] = c, nd, prog
                return
        if c > self.best_n + 3:
            return
        self.pool.append([c, nd, vals, prog])
        self._pv = None
        self.pool = [e for e in self.pool if e[0] <= self.best_n + 3]
        while len(self.pool) > self.POOL_CAP:
            bi, bs = 0, None
            for i, e in enumerate(self.pool):
                sim = 0.0
                for j, f in enumerate(self.pool):
                    if i != j and f[0] <= e[0]:
                        sim = max(sim, self._jac(e[2], f[2]))
                s = (e[0] - self.best_n) + 2.0 * sim
                if bs is None or s > bs:
                    bs, bi = s, i
            self.pool.pop(bi)

    def _restart(self):
        if not self.pool:
            return
        ws = [math.exp(-(e[0] - self.best_n) * 0.9) for e in self.pool]
        for _ in range(4):
            r = self.rng.random() * sum(ws)
            pick = self.pool[-1]
            for w, e in zip(ws, self.pool):
                r -= w
                if r <= 0:
                    pick = e
                    break
            if pick[2] != self.cur_vals or len(self.pool) == 1:
                break
        self.cur, self.cur_c, self.cur_vals = pick[1], pick[0], pick[2]
        self.kick = True

    # -- moves
    def _xmerge(self, cur, other, frac):
        pz, rng = self.pz, self.rng
        need = list(pz.need)
        rng.shuffle(need)
        k = max(1, int(round(frac * len(need))))
        merged = closure(pz, cur, need[k:])
        bn = closure(pz, other[1], need[:k])
        if merged is None or bn is None:
            return None
        order = topo(pz, bn)
        if order is None:
            return None
        for v in order:
            if v not in merged:
                merged[v] = bn[v]
        return closure(pz, merged, pz.need)

    def _move(self, cur, cur_c, temp):
        pz, rng = self.pz, self.rng
        need = pz.need
        if self.kick:
            self.kick = False
            frac = rng.uniform(0.45, 0.75)
        else:
            frac = 0.06 + 0.66 * (rng.random() ** 1.7)
        others = [e for e in self.pool if e[2] != self.cur_vals]
        modes = ["tg", "tg", "tg", "band", "sub", "rnd"]
        if others:
            modes += ["xr", "xr", "xm"]
        m = rng.choice(modes)
        if m == "xm":
            return self._xmerge(cur, rng.choice(others), frac)
        if m in ("tg", "xr"):
            k = max(1, min(len(need), int(round(frac * len(need)))))
            freed = set(rng.sample(need, k))
            keep = closure(pz, cur, [t for t in need if t not in freed])
        else:
            cons = {}
            for v, (op, x, y) in cur.items():
                cons.setdefault(x, []).append(v)
                if y != x:
                    cons.setdefault(y, []).append(v)
            inter = [v for v in cur if v not in pz.needset] or list(cur)
            if not inter:
                return None
            if m == "band":
                sv = sorted(cur)
                n = len(sv)
                span = max(1, int(frac * n * 0.5))
                i0 = rng.randrange(max(1, n - span + 1))
                seeds = sv[i0:i0 + span]
            elif m == "sub":
                seeds = rng.sample(inter, max(1, min(len(inter), int(frac * len(inter) * 0.2) + 1)))
            else:
                seeds = rng.sample(inter, max(1, min(len(inter), int(frac * len(inter) * 0.5) + 1)))
            rem, st = set(), list(seeds)
            while st:
                u = st.pop()
                if u in rem:
                    continue
                rem.add(u)
                st.extend(cons.get(u, ()))
            keep = {v: d for v, d in cur.items() if v not in rem}
        if keep is None:
            return None
        removed = [v for v in cur if v not in keep and v not in pz.needset]
        tabu = set()
        if m == "xr":
            hints = set(self.donors)
            hints.update(rng.choice(others)[1])
        else:
            hints = set(self.donors)
            hints.update(self._poolvals())
            if rng.random() < 0.4:
                tabu = set(removed)  # force genuinely novel intermediates
                hints.difference_update(tabu)
            else:
                hints.update(removed)
        pend = [t for t in need if t not in keep]
        live = closure(pz, keep, [t for t in need if t in keep]) or {}
        cap = cur_c + 5 + (len(keep) - len(live))
        b = Builder(pz, keep, rng, hints, tabu, cap, temp=rng.uniform(0.2, 1.0),
                    order=rng.choice(("asc", "desc", "rand", "rand")),
                    two_depth=1 if rng.random() < 0.75 else 0)
        b.repair(pend)
        return closure(pz, b.node, need)

    def _iterate(self, temp):
        pz, rng = self.pz, self.rng
        cur, cur_c = self.cur, self.cur_c
        try:
            cand = self._move(cur, cur_c, temp)
        except Abort:
            return False
        if cand is None:
            return False
        c = len(cand)
        if c > cur_c + 10:
            return False
        cand = compact(pz, cand, rng, 2 if c <= cur_c + 2 else 1)
        if cand is None:
            return False
        c = len(cand)
        if c < self.closest:
            self.closest = c
        d = c - cur_c
        vals = None
        if d < 0:
            acc = True
        elif d == 0:
            vals = frozenset(cand)
            acc = vals != self.cur_vals and rng.random() < 0.65
        else:
            acc = rng.random() < math.exp(-d / temp)
        if not acc:
            return False
        prog = schedule(pz, cand, rng)
        if prog is None:
            return False
        if vals is None:
            vals = frozenset(cand)
        if len(prog) < self.best_n:
            self._emit(prog)
        self.cur, self.cur_c, self.cur_vals = cand, c, vals
        self.accepts += 1
        if c <= self.best_n + 3:
            self._pool_add(c, cand, prog)
        return d < 0

    def run(self):
        pz = self.pz
        if not pz.need or not self.init:
            return
        self.init.sort(key=lambda e: e[0])
        for c, nd, sp in self.init:
            if c < self.best_n:
                self._emit(sp)
        for c, nd, sp in self.init:
            self._pool_add(c, nd, sp)
        self.cur_c, self.cur, _ = self.init[0]
        self.cur_vals = frozenset(self.cur)
        deadline = self.t0 + self.T - 1.5
        cycle = max(90.0, min(900.0, self.T / 3.0))
        stall = 0
        last_restart = time.time()
        while True:
            now = time.time()
            if now >= deadline:
                break
            self.iters += 1
            phase = ((now - self.t0) % cycle) / cycle
            temp = 1.8 * (0.1 / 1.8) ** phase
            if self._iterate(temp):
                stall = 0
            else:
                stall += 1
            if stall >= 300 and now - last_restart > 15.0:
                self._restart()
                stall = 0
                last_restart = now


def parse_stdin(raw):
    if not raw or raw[0] != "P":
        raise ValueError("bad header")
    pid = raw[1]
    i = 2
    ns = int(raw[i]); i += 1
    starts = [int(x) for x in raw[i:i + ns]]; i += ns
    nt = int(raw[i]); i += 1
    targets = [int(x) for x in raw[i:i + nt]]; i += nt
    L = int(raw[i]); R = int(raw[i + 1]); n = int(raw[i + 2]); i += 3
    prog = []
    for _ in range(n):
        prog.append([raw[i], int(raw[i + 1]), int(raw[i + 2]), int(raw[i + 3])])
        i += 4
    donors, elites = [], []
    while i < len(raw):
        tag = raw[i]
        if tag == "D":
            nd = int(raw[i + 1])
            donors = [int(x) for x in raw[i + 2:i + 2 + nd]]
            i += 2 + nd
        elif tag == "E":
            m = int(raw[i + 1]); i += 2
            for _ in range(m):
                ln = int(raw[i]); i += 1
                pr = []
                for _ in range(ln):
                    pr.append([raw[i], int(raw[i + 1]), int(raw[i + 2]), int(raw[i + 3])])
                    i += 4
                elites.append(pr)
        else:
            break
    return Puzzle(pid, starts, targets, L, R), prog, donors, elites


def main():
    argv = sys.argv[1:]
    T = float(argv[0]) if argv else 60.0
    seed = int(argv[1]) if len(argv) > 1 else 1
    try:
        pz, prog, donors, elites = parse_stdin(sys.stdin.read().split())
    except Exception as e:
        print("vsa5eng: bad input: %s" % e, file=sys.stderr, flush=True)
        sys.exit(1)
    if pz.replay(prog) is None:
        print("vsa5eng: base program does not replay", file=sys.stderr, flush=True)
        print("B %s %d %d %d" % (pz.pid, len(prog), len(prog), len(prog)), flush=True)
        return
    eng = Engine(pz, prog, elites, donors, seed, T)
    try:
        eng.run()
    finally:
        eng.report()


if __name__ == "__main__":
    main()
