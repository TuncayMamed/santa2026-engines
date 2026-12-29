#!/usr/bin/env python3
"""
VSA5: executable-length arithmetic DAG annealer.

Standard interface:
    python farm/vsa5eng.py SECONDS SEED WORKDIR [1long]

stdin:
    P pid ns starts... nt targets... limit registers nprog
    op a b c
    ...
    [D nd donors...]

stdout:
    R pid previous_length new_length
    op a b c
    ...
    B pid original_length closest_length best_length

Diagnostics are written exclusively to stderr.

Optional arguments:
    --state PATH
    --bank PATH
    --archive PATH
    --deadline MONOTONIC_TIMESTAMP
    --epochs N

Only Python standard-library dependencies are required.
"""

import argparse
import collections
import hashlib
import json
import math
import os
import random
import sys
import tempfile
import time
from pathlib import Path


CLOCK = time.monotonic
MAX_PROGRAM = 4096
CHECKPOINT_VERSION = 1


class SearchExpired(Exception):
    pass


class InvalidCandidate(Exception):
    pass


def stable_hash(*parts):
    h = hashlib.blake2b(digest_size=8)
    for x in parts:
        b = str(x).encode("utf-8")
        h.update(len(b).to_bytes(4, "little"))
        h.update(b)
    return int.from_bytes(h.digest(), "little")


def atomic_json(path, obj):
    if not path:
        return

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp = tempfile.mkstemp(
        prefix=path.name + ".",
        dir=str(path.parent),
    )

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, separators=(",", ":"))
            f.flush()
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def read_json(path, default):
    if not path:
        return default

    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, TypeError):
        return default


def arithmetic(op, a, b, limit):
    if op == "+":
        v = a + b
    elif op == "-":
        v = a - b
    elif op == "*":
        v = a * b
    elif op == "/":
        if b == 0 or a % b:
            return None
        v = a // b
    else:
        return None

    return v if 1 <= v <= limit else None


def canonical_recipe(op, a, b):
    if op in ("+", "*") and a > b:
        a, b = b, a
    return op, a, b


class Puzzle:
    __slots__ = (
        "pid", "starts", "targets", "limit", "regs",
        "start_set", "target_set", "fingerprint",
    )

    def __init__(self, pid, starts, targets, limit, regs):
        self.pid = str(pid)
        self.starts = tuple(starts)
        self.targets = tuple(sorted(set(targets)))
        self.limit = int(limit)
        self.regs = int(regs)

        self.start_set = frozenset(starts)
        self.target_set = frozenset(targets)

        if not self.starts:
            raise ValueError("Puzzle has no starting values")

        if not 1 <= self.regs or len(starts) > self.regs:
            raise ValueError("Invalid register count")

        self.fingerprint = str(stable_hash(
            self.pid,
            self.starts,
            self.targets,
            self.limit,
            self.regs,
        ))

    def decode(self, prog):
        """
        Strict replay and conversion to a value derivation DAG.

        The first production of each non-start value supplies its recipe.
        Repeated physical productions remain accounted for in len(prog).
        """
        if not isinstance(prog, list) or len(prog) > MAX_PROGRAM:
            return None

        regs = list(self.starts) + [None] * (
            self.regs - len(self.starts)
        )

        need = set(self.targets) - self.start_set
        recipes = {}
        order = []

        for ins in prog:
            if not isinstance(ins, (list, tuple)) or len(ins) != 4:
                return None

            op, i, j, d = ins

            if not (
                type(i) is int and
                type(j) is int and
                type(d) is int and
                0 <= i < self.regs and
                0 <= j < self.regs and
                0 <= d < self.regs
            ):
                return None

            a, b = regs[i], regs[j]

            if a is None or b is None:
                return None

            v = arithmetic(op, a, b, self.limit)

            if v is None:
                return None

            regs[d] = v
            need.discard(v)

            if v not in self.start_set and v not in recipes:
                recipes[v] = canonical_recipe(op, a, b)
                order.append(v)

        if need:
            return None

        return recipes, order

    def valid(self, prog):
        return self.decode(prog) is not None


def parse_input():
    tokens = sys.stdin.read().split()
    it = iter(tokens)

    try:
        if next(it) != "P":
            raise ValueError("Expected P header")

        pid = next(it)

        ns = int(next(it))
        starts = [int(next(it)) for _ in range(ns)]

        nt = int(next(it))
        targets = [int(next(it)) for _ in range(nt)]

        limit = int(next(it))
        regs = int(next(it))
        n = int(next(it))

        if not 0 <= n <= MAX_PROGRAM:
            raise ValueError("Invalid program length")

        prog = [
            [next(it), int(next(it)), int(next(it)), int(next(it))]
            for _ in range(n)
        ]

        donors = []

        marker = next(it, None)

        if marker is not None:
            if marker != "D":
                raise ValueError("Unexpected trailing data")

            nd = int(next(it))
            donors = [int(next(it)) for _ in range(nd)]

        if next(it, None) is not None:
            raise ValueError("Unexpected trailing tokens")

    except StopIteration as exc:
        raise ValueError("Truncated P input") from exc

    puzzle = Puzzle(pid, starts, targets, limit, regs)

    if not puzzle.valid(prog):
        raise ValueError("Initial program fails replay")

    donors = list(dict.fromkeys(
        v for v in donors
        if 1 <= v <= limit
        and v not in puzzle.start_set
        and v not in puzzle.target_set
    ))

    return puzzle, prog, donors


def reachable_graph(puzzle, recipes, preferred_order):
    """
    Remove unreachable recipes and preserve a known topological order.
    """
    needed = set()
    stack = list(puzzle.targets)

    while stack:
        v = stack.pop()

        if v in puzzle.start_set or v in needed:
            continue

        rec = recipes.get(v)

        if rec is None:
            raise InvalidCandidate()

        needed.add(v)
        _, a, b = rec
        stack.append(a)
        stack.append(b)

    order = [v for v in preferred_order if v in needed]

    if len(order) != len(needed):
        raise InvalidCandidate()

    seen = set(puzzle.start_set)

    for v in order:
        _, a, b = recipes[v]

        if a not in seen or b not in seen:
            raise InvalidCandidate()

        seen.add(v)

    return {v: recipes[v] for v in order}, order


class State:
    __slots__ = (
        "program", "recipes", "order", "values", "cost",
        "signature", "users",
    )

    def __init__(self, program, recipes, order):
        self.program = program
        self.recipes = recipes
        self.order = order
        self.values = frozenset(order)
        self.cost = len(program)

        self.signature = tuple(
            (v, recipes[v]) for v in sorted(recipes)
        )

        users = collections.defaultdict(list)

        for v in order:
            _, a, b = recipes[v]
            users[a].append(v)
            if b != a:
                users[b].append(v)

        self.users = dict(users)

    @classmethod
    def from_program(cls, puzzle, program):
        decoded = puzzle.decode(program)

        if decoded is None:
            raise InvalidCandidate()

        recipes, order = reachable_graph(
            puzzle, decoded[0], decoded[1]
        )

        return cls(program, recipes, order)


class Scheduler:
    """
    Allocate physical registers to a derivation DAG.

    A target is considered satisfied at its production step. It is not
    artificially kept live until the end of the program.

    A source whose final use occurs at the current instruction may
    supply the destination register of that same instruction.

    If necessary, an inexpensive value can be rematerialized to shorten
    its live interval. Duplicate productions count as instructions.
    """

    def __init__(self, puzzle, rng, check):
        self.p = puzzle
        self.rng = rng
        self.check = check

    def dfs_order(self, recipes):
        roots = list(self.p.targets)
        self.rng.shuffle(roots)

        finished = set(self.p.start_set)
        visiting = set()
        result = []

        for root in roots:
            if root in finished:
                continue

            stack = [(root, False)]

            while stack:
                v, expanded = stack.pop()

                if v in finished:
                    continue

                if expanded:
                    visiting.discard(v)
                    finished.add(v)
                    result.append(v)
                    continue

                if v in visiting or v not in recipes:
                    raise InvalidCandidate()

                visiting.add(v)
                _, a, b = recipes[v]

                if self.rng.random() < 0.5:
                    a, b = b, a

                stack.append((v, True))

                if b not in finished:
                    stack.append((b, False))

                if a not in finished:
                    stack.append((a, False))

        return result

    def priority_order(self, recipes, preferred):
        """
        Randomized ready-list scheduling.

        Prefer instructions which retire existing live operands,
        while retaining some variation in the topological order.
        """
        remaining = collections.Counter()
        users = collections.defaultdict(list)
        degree = {}
        position = {v: i for i, v in enumerate(preferred)}

        for v, (_, a, b) in recipes.items():
            deps = {a, b}
            degree[v] = sum(x in recipes for x in deps)

            for x in deps:
                users[x].append(v)
                remaining[x] += 1

        ready = [v for v in preferred if degree[v] == 0]
        output = []

        while ready:
            if len(ready) <= 8:
                candidates = range(len(ready))
            else:
                candidates = self.rng.sample(range(len(ready)), 8)

            def priority(i):
                v = ready[i]
                _, a, b = recipes[v]

                retired = int(remaining[a] == 1)

                if b != a:
                    retired += int(remaining[b] == 1)

                terminal = int(remaining[v] == 0)

                return (
                    2.0 * retired
                    + terminal
                    - 0.002 * position[v]
                    + self.rng.random() * 0.4
                )

            i = max(candidates, key=priority)
            v = ready[i]

            ready[i] = ready[-1]
            ready.pop()

            output.append(v)

            _, a, b = recipes[v]

            remaining[a] -= 1

            if a != b:
                remaining[b] -= 1

            for u in users[v]:
                degree[u] -= 1
                if degree[u] == 0:
                    ready.append(u)

        if len(output) != len(recipes):
            raise InvalidCandidate()

        return output

    def allocate(self, recipes, order):
        """
        Return (program, None) on success.

        On pressure failure return (None, failure_information).
        Liveness is computed between physical definitions, including
        any rematerialized definitions.
        """
        uses = collections.defaultdict(collections.deque)
        defs = collections.defaultdict(collections.deque)

        for i, v in enumerate(order):
            _, a, b = recipes[v]
            uses[a].append(i)
            if b != a:
                uses[b].append(i)
            defs[v].append(i)

        def needed(v):
            if not uses[v]:
                return False
            return not defs[v] or uses[v][0] < defs[v][0]

        location = {}
        free = []

        for i, v in enumerate(self.p.starts):
            if v not in location and needed(v):
                location[v] = i
            else:
                free.append(i)

        free.extend(range(len(self.p.starts), self.p.regs))

        program = []

        for i, v in enumerate(order):
            op, a, b = recipes[v]

            if a not in location or b not in location:
                return None, None

            ra, rb = location[a], location[b]

            defs[v].popleft()
            uses[a].popleft()

            if a != b:
                uses[b].popleft()

            # Reads take place before the destination is overwritten.
            if not needed(a):
                free.append(location.pop(a))

            if b != a and not needed(b):
                free.append(location.pop(b))

            if v in location:
                free.append(location.pop(v))

            if not free:
                options = []

                for x in location:
                    if x in self.p.start_set or not uses[x]:
                        continue

                    next_use = uses[x][0]

                    if next_use <= i:
                        continue

                    _, u, w = recipes[x]

                    # Both parents must already be live here.
                    # Inserting a copy can extend their future lives,
                    # but will not increase pressure before this point.
                    if u in location and w in location:
                        options.append((next_use - i, x, next_use))

                return None, (i, options)

            rd = free.pop()
            program.append([op, ra, rb, rd])

            if needed(v):
                location[v] = rd
            else:
                free.append(rd)

        return program, None

    def compile(self, recipes, order, max_cost):
        """
        Produce the cheapest successful schedule found.

        The number of distinct reachable values is a valid lower bound,
        never the optimization objective itself.
        """
        if len(order) > max_cost or len(order) > MAX_PROGRAM:
            return None

        best = None

        for attempt in range(4):
            self.check()

            if attempt == 0:
                scheduled = list(order)
            elif attempt == 1:
                scheduled = self.dfs_order(recipes)
            elif attempt == 2:
                scheduled = self.priority_order(recipes, order)
            else:
                scheduled = self.dfs_order(recipes)

            # This is a computational budget for spill repair, not
            # a fixed-size move array. It adapts to the cost allowance.
            spill_budget = min(
                max_cost - len(scheduled),
                max(4, len(scheduled) // 8),
            )

            for _ in range(spill_budget + 1):
                self.check()

                if len(scheduled) > MAX_PROGRAM:
                    break

                program, failure = self.allocate(recipes, scheduled)

                if program is not None:
                    if best is None or len(program) < len(best):
                        best = program
                    break

                if not failure or len(scheduled) >= max_cost:
                    break

                _, options = failure

                if not options:
                    break

                # Evict the longest gap and rematerialize immediately
                # before its next use.
                _, victim, next_use = max(options)
                scheduled.insert(next_use, victim)

            if best is not None and len(best) == len(order):
                break

        return best


class RecipeMemory:
    """
    Learned arithmetic recipes.

    This memory survives accepted moves, rejected moves and epochs.
    It is deliberately not limited by the old MV=320 move array.
    """

    def __init__(self):
        self.by_value = collections.defaultdict(dict)

    def add(self, value, recipe):
        self.by_value[value][recipe] = None

    def learn(self, recipes):
        for v, rec in recipes.items():
            self.add(v, rec)

    def alternatives(self, value):
        return self.by_value.get(value, {})


def inverse_options(t, x, limit):
    """
    Yield (missing_operand, recipe_for_t) for an existing operand x.
    All identities here are exact integer identities.
    """
    if t > x:
        y = t - x
        yield y, canonical_recipe("+", x, y)

    if x > t:
        y = x - t
        yield y, ("-", x, y)

    y = t + x
    if y <= limit:
        yield y, ("-", y, x)

    if t % x == 0:
        y = t // x
        yield y, canonical_recipe("*", x, y)

    if x % t == 0:
        y = x // t
        yield y, ("/", x, y)

    if t <= limit // x:
        y = t * x
        yield y, ("/", y, x)


class Builder:
    """
    Construct a fresh topologically valid partial DAG.

    Available values always have fully constructed derivations.
    Unavailable values cannot accidentally be referenced by a move.
    """

    def __init__(
        self,
        puzzle,
        rng,
        memory,
        donors,
        check,
        max_nodes,
        forbidden,
        old_recipes,
    ):
        self.p = puzzle
        self.rng = rng
        self.memory = memory
        self.donors = donors
        self.check = check
        self.max_nodes = max_nodes
        self.forbidden = forbidden
        self.old_recipes = old_recipes

        self.available = set(puzzle.start_set)
        self.pool = list(dict.fromkeys(puzzle.starts))
        self.recipes = {}
        self.order = []
        self.active = set()

        self.pair_index = {}
        self.index_size = 0
        self.pivot = None

    def mark(self):
        return len(self.order)

    def rollback(self, mark):
        if mark == len(self.order):
            return

        while len(self.order) > mark:
            v = self.order.pop()
            self.available.remove(v)
            self.pool.pop()
            del self.recipes[v]

        # The pair index may mention reverted values.
        self.pair_index.clear()
        self.index_size = 0

    def add(self, v, rec):
        if v in self.available:
            return True

        if len(self.order) >= self.max_nodes:
            return False

        op, a, b = rec

        if a not in self.available or b not in self.available:
            return False

        if arithmetic(op, a, b, self.p.limit) != v:
            return False

        rec = canonical_recipe(op, a, b)

        self.available.add(v)
        self.pool.append(v)
        self.recipes[v] = rec
        self.order.append(v)

        self.memory.add(v, rec)
        return True

    def sample_pool(self, count):
        if len(self.pool) <= count:
            xs = self.pool[:]
            self.rng.shuffle(xs)
            return xs

        xs = self.rng.sample(self.pool, count)

        if self.pivot is not None and self.pivot in self.available:
            xs.insert(0, self.pivot)

        return xs

    def one_step(self, t, avoid=None):
        if t in self.available:
            return True

        alternatives = []
        fallback = None

        for rec in self.memory.alternatives(t):
            _, a, b = rec
            if a in self.available and b in self.available:
                if rec == avoid:
                    fallback = rec
                else:
                    alternatives.append(rec)

        if alternatives and self.rng.random() < 0.65:
            return self.add(t, self.rng.choice(alternatives))

        xs = self.pool[:]
        self.rng.shuffle(xs)

        if self.pivot is not None and self.pivot in self.available:
            xs.insert(0, self.pivot)

        for x in xs:
            for y, rec in inverse_options(t, x, self.p.limit):
                if y not in self.available:
                    continue

                if rec == avoid:
                    fallback = rec
                else:
                    alternatives.append(rec)

            if len(alternatives) >= 5:
                break

        if alternatives:
            return self.add(t, self.rng.choice(alternatives))

        if fallback is not None and avoid is None:
            return self.add(t, fallback)

        return False

    def extend_pair_index(self):
        """
        Index arithmetic results of existing pairs.

        This is lazy and incremental within a reconstruction. It makes
        two-instruction bridge searches substantially cheaper than
        repeatedly enumerating all triples.
        """
        p = self.pool
        limit = self.p.limit
        idx = self.pair_index

        for i in range(self.index_size, len(p)):
            if i % 8 == 0:
                self.check()

            a = p[i]

            for j in range(i + 1):
                b = p[j]

                x = a + b
                if x <= limit:
                    idx.setdefault(x, ("+", a, b))

                if a > b:
                    idx.setdefault(a - b, ("-", a, b))
                elif b > a:
                    idx.setdefault(b - a, ("-", b, a))

                if a <= limit // b:
                    idx.setdefault(a * b, ("*", a, b))

                if a % b == 0:
                    idx.setdefault(a // b, ("/", a, b))

                if b != a and b % a == 0:
                    idx.setdefault(b // a, ("/", b, a))

        self.index_size = len(p)

    def bridge(self, t, avoid=None):
        self.extend_pair_index()

        xs = self.sample_pool(80)
        choices = []

        for x in xs:
            for y, rec in inverse_options(t, x, self.p.limit):
                if y == t or y in self.available:
                    continue

                yrec = self.pair_index.get(y)

                if yrec is None or rec == avoid:
                    continue

                # Prefer a new, non-banned intermediate.
                novelty = int(y not in self.old_recipes)
                novelty += int(y not in self.forbidden)
                novelty += int(x == self.pivot)

                choices.append((
                    novelty + self.rng.random() * 1.5,
                    y, yrec, rec,
                ))

            if len(choices) >= 16:
                break

        if not choices:
            return False

        _, y, yrec, trec = max(choices)
        mark = self.mark()

        if self.add(y, yrec) and self.add(t, trec):
            return True

        self.rollback(mark)
        return False

    def make_pivot(self):
        """
        Create a possible shared radix or arithmetic hub.

        Unused pivots are removed by reachability pruning, so adding
        a pivot does not automatically increase the final objective.
        """
        if not self.pool:
            return False

        if self.donors and self.rng.random() < 0.45:
            for _ in range(6):
                v = self.rng.choice(self.donors)

                if v not in self.available and self.one_step(v):
                    self.pivot = v
                    return True

        for _ in range(24):
            a = self.rng.choice(self.pool)
            b = self.rng.choice(self.pool)
            op = self.rng.choice(("+", "*", "-", "/"))

            if op == "-" and a < b:
                a, b = b, a

            v = arithmetic(op, a, b, self.p.limit)

            if (
                v is None or
                v in self.available or
                v in self.forbidden or
                v <= 1
            ):
                continue

            if self.add(v, (op, a, b)):
                self.pivot = v
                return True

        return False

    def donor_recipe(self, t, donor, depth):
        """
        Transplant a complete donor ancestry, terminating at any
        already-available value. This is structural crossover, not
        just appending donor integers to the search pool.
        """
        if t in self.available:
            return True

        if depth <= 0 or t in self.active:
            return False

        rec = donor.get(t)

        if rec is None:
            return False

        self.check()
        mark = self.mark()
        self.active.add(t)

        try:
            _, a, b = rec

            if not self.donor_recipe(a, donor, depth - 1):
                self.rollback(mark)
                return False

            if not self.donor_recipe(b, donor, depth - 1):
                self.rollback(mark)
                return False

            if not self.add(t, rec):
                self.rollback(mark)
                return False

            return True
        finally:
            self.active.remove(t)

    def synthesize(self, t, depth, avoid=None):
        """
        Bounded inverse arithmetic synthesis.

        Methods:
          1. Existing parent pairs.
          2. Two-instruction arithmetic bridges.
          3. Quotient/residual decomposition.
          4. Recursive inverse arithmetic.

        All partial attempts are transactional.
        """
        self.check()

        if t in self.available:
            return True

        if (
            depth < 0 or
            t in self.active or
            len(self.order) >= self.max_nodes
        ):
            return False

        if self.one_step(t, avoid):
            return True

        if depth == 0:
            return False

        self.active.add(t)

        try:
            if self.bridge(t, avoid):
                return True

            if depth < 2:
                return False

            xs = self.sample_pool(18)

            if self.pivot is not None and self.pivot in self.available:
                xs.insert(0, self.pivot)

            decompositions = []

            for x in xs:
                if x <= 1 or x >= t:
                    continue

                q, r = divmod(t, x)

                if q <= 0:
                    continue

                if r == 0:
                    rec = canonical_recipe("*", q, x)

                    if rec != avoid:
                        decompositions.append((
                            int(q not in self.available),
                            -int(x == self.pivot),
                            self.rng.random(),
                            q, x, 0, "*",
                        ))
                else:
                    multiple = q * x

                    if multiple <= self.p.limit:
                        decompositions.append((
                            int(q not in self.available)
                            + int(r not in self.available),
                            -int(x == self.pivot),
                            self.rng.random(),
                            q, x, r, "+",
                        ))

                    q2 = q + 1
                    r2 = x - r

                    if q2 * x <= self.p.limit:
                        decompositions.append((
                            int(q2 not in self.available)
                            + int(r2 not in self.available),
                            -int(x == self.pivot),
                            self.rng.random(),
                            q2, x, r2, "-",
                        ))

            decompositions.sort()

            for _, _, _, q, x, r, op in decompositions[:5]:
                mark = self.mark()

                if not self.synthesize(q, depth - 1):
                    self.rollback(mark)
                    continue

                if r and not self.synthesize(r, depth - 2):
                    self.rollback(mark)
                    continue

                product = q * x

                if not self.add(product, ("*", q, x)):
                    self.rollback(mark)
                    continue

                if op == "*":
                    if product == t:
                        return True
                else:
                    rec = canonical_recipe(op, product, r)

                    if rec != avoid and self.add(t, rec):
                        return True

                self.rollback(mark)

            # Additional inverse search. Only descend into smaller
            # missing operands to avoid uncontrolled expansion.
            for x in xs[:6]:
                opts = [
                    (y, rec)
                    for y, rec in inverse_options(
                        t, x, self.p.limit
                    )
                    if (
                        0 < y < t and
                        y not in self.active and
                        rec != avoid
                    )
                ]

                self.rng.shuffle(opts)

                for y, rec in opts[:2]:
                    mark = self.mark()

                    if (
                        self.synthesize(y, depth - 1) and
                        self.add(t, rec)
                    ):
                        return True

                    self.rollback(mark)

            return False

        finally:
            self.active.remove(t)


class EliteArchive:
    """
    A small quality-diversity archive.

    Distance is measured on intermediate values, excluding starts and
    targets. Register renamings therefore do not create fake diversity.
    """

    def __init__(self, puzzle, capacity=16):
        self.p = puzzle
        self.capacity = capacity
        self.items = []

    def interior(self, state):
        return state.values - self.p.target_set

    def distance(self, a, b):
        aa = self.interior(a)
        bb = self.interior(b)
        return len(aa ^ bb) / max(1, len(aa | bb))

    def add(self, state, best_cost):
        if state.cost > best_cost + 12:
            return

        for i, existing in enumerate(self.items):
            if existing.signature == state.signature:
                if state.cost < existing.cost:
                    self.items[i] = state
                return

        self.items.append(state)

        self.items = [
            s for s in self.items
            if s.cost <= best_cost + 12
        ]

        if len(self.items) <= self.capacity:
            return

        self.items.sort(key=lambda s: s.cost)

        retained = [self.items[0]]
        remaining = self.items[1:]

        while remaining and len(retained) < self.capacity:
            def utility(s):
                distance = min(
                    self.distance(s, r) for r in retained
                )
                return (
                    distance
                    - 0.035 * (s.cost - best_cost)
                )

            chosen = max(remaining, key=utility)
            retained.append(chosen)
            remaining.remove(chosen)

        self.items = retained

    def diverse(self, current, rng):
        if not self.items:
            return current

        choices = [
            s for s in self.items
            if s.signature != current.signature
        ]

        if not choices:
            return current

        choices.sort(
            key=lambda s: (
                self.distance(current, s)
                - 0.025 * (s.cost - current.cost)
            ),
            reverse=True,
        )

        return rng.choice(choices[:min(5, len(choices))])


class Annealer:
    def __init__(
        self,
        puzzle,
        program,
        donors,
        seed,
        deadline,
        epochs,
        state_path=None,
        bank_path=None,
        archive_path=None,
    ):
        self.p = puzzle
        self.rng = random.Random(seed)
        self.seed = seed
        self.deadline = deadline
        self.epochs = max(1, epochs)

        self.state_path = state_path
        self.bank_path = bank_path
        self.archive_path = archive_path

        self.original = len(program)
        self.best = State.from_program(puzzle, program)
        self.current = self.best
        self.closest = self.original

        self.donors = list(donors)
        self.memory = RecipeMemory()
        self.memory.learn(self.best.recipes)

        self.archive = EliteArchive(puzzle)
        self.archive.add(self.best, self.best.cost)

        self.scheduler = Scheduler(
            puzzle, self.rng, self.check
        )

        self.stats = collections.Counter()
        self.steps = 0
        self.last_best_step = 0
        self.cumulative_steps = 0
        self.last_checkpoint = CLOCK()

        self.load_bank()
        self.load_checkpoint()

    def check(self):
        if CLOCK() >= self.deadline:
            raise SearchExpired()

    def emit(self, state):
        if not self.p.valid(state.program):
            raise RuntimeError("Refusing invalid improvement")

        if state.cost >= self.best.cost:
            return

        old = self.best.cost
        self.best = state
        self.last_best_step = self.steps

        # One write prevents incomplete logical records from normal
        # interleaving. An external kill may still truncate the tail;
        # the driver explicitly handles that case.
        lines = [
            f"R {self.p.pid} {old} {state.cost}"
        ]

        lines.extend(
            f"{op} {a} {b} {c}"
            for op, a, b, c in state.program
        )

        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()

        self.stats["wins"] += 1

    def load_bank(self):
        bank = read_json(self.bank_path, [])

        if not isinstance(bank, list):
            return

        for program in bank:
            if CLOCK() >= self.deadline:
                break

            try:
                state = State.from_program(self.p, program)
            except (InvalidCandidate, TypeError, ValueError):
                continue

            self.memory.learn(state.recipes)

            for v in state.order:
                if (
                    v not in self.p.target_set and
                    v not in self.p.start_set
                ):
                    self.donors.append(v)

            if state.cost < self.best.cost:
                self.emit(state)
                self.current = state

            self.archive.add(state, self.best.cost)

        self.donors = list(dict.fromkeys(self.donors))

    def load_checkpoint(self):
        data = read_json(self.state_path, {})

        if not isinstance(data, dict):
            return

        if (
            data.get("version") != CHECKPOINT_VERSION or
            data.get("puzzle") != self.p.fingerprint
        ):
            return

        saved = data.get("archive", [])

        if not isinstance(saved, list):
            saved = []

        for program in [
            data.get("best"),
            *saved,
        ]:
            if CLOCK() >= self.deadline:
                break

            try:
                state = State.from_program(self.p, program)
            except (InvalidCandidate, TypeError, ValueError):
                continue

            self.memory.learn(state.recipes)

            if state.cost < self.best.cost:
                self.emit(state)

            self.archive.add(state, self.best.cost)

        try:
            current = State.from_program(
                self.p, data.get("current")
            )

            if current.cost <= self.best.cost + 12:
                self.current = current
                self.memory.learn(current.recipes)
            else:
                self.current = self.best

        except (InvalidCandidate, TypeError, ValueError):
            self.current = self.best

        try:
            self.cumulative_steps = max(
                0, int(data.get("steps", 0))
            )
        except (ValueError, TypeError):
            self.cumulative_steps = 0

        print(
            f"restored pid={self.p.pid} "
            f"best={self.best.cost} "
            f"current={self.current.cost} "
            f"prior_steps={self.cumulative_steps}",
            file=sys.stderr,
            flush=True,
        )

    def save(self):
        eligible = [
            s for s in self.archive.items
            if s.cost <= self.best.cost + 12
        ]

        if self.state_path:
            atomic_json(self.state_path, {
                "version": CHECKPOINT_VERSION,
                "puzzle": self.p.fingerprint,
                "best": self.best.program,
                "current": self.current.program,
                "archive": [s.program for s in eligible],
                "steps": self.cumulative_steps + self.steps,
                "seed": self.seed,
            })

        if self.archive_path:
            atomic_json(self.archive_path, [
                s.program for s in eligible
                if (
                    s.cost <= self.best.cost + 2 and
                    s.signature != self.best.signature
                )
            ])

        self.last_checkpoint = CLOCK()

    def destroy(self, state, mode, intensity):
        """
        Select a connected damaged region.

        Growing toward parents replaces arithmetic ancestry.
        Growing toward users changes multiple consumers of a hub.
        """
        order = state.order

        if not order:
            return set()

        n = len(order)

        if mode == "hub":
            hubs = [
                v for v in order
                if len(state.users.get(v, ())) >= 2
            ]

            anchor = self.rng.choice(hubs or order)

        elif mode in ("target", "crossover"):
            roots = [
                t for t in self.p.targets
                if t in state.recipes
            ]

            anchor = self.rng.choice(roots or order)

        else:
            anchor = self.rng.choice(order)

        if mode == "large":
            fraction = self.rng.uniform(0.18, 0.48)
        elif mode == "target":
            fraction = self.rng.uniform(0.08, 0.30)
        elif mode == "hub":
            fraction = self.rng.uniform(0.04, 0.22)
        elif mode == "crossover":
            fraction = self.rng.uniform(0.05, 0.35)
        else:
            fraction = self.rng.uniform(0.01, 0.10)

        desired = max(
            1,
            min(n, int(n * fraction * intensity) + 1),
        )

        damaged = {anchor}
        frontier = [anchor]

        while frontier and len(damaged) < desired:
            v = self.rng.choice(frontier)

            _, a, b = state.recipes[v]

            parents = [
                x for x in (a, b)
                if x in state.recipes and x not in damaged
            ]

            children = [
                x for x in state.users.get(v, ())
                if x not in damaged
            ]

            if mode == "hub":
                candidates = children + children + parents
            else:
                candidates = parents + parents + children

            if not candidates:
                frontier.remove(v)
                continue

            u = self.rng.choice(candidates)
            damaged.add(u)
            frontier.append(u)

        return damaged

    def repair(self, state, mode, intensity, allowance):
        self.check()

        removed = self.destroy(state, mode, intensity)

        if not removed:
            return None

        # Walk backward from targets, stopping at the damaged region.
        # Only exposed boundary values must be reconstructed.
        required = set()
        boundary = set()
        stack = list(self.p.targets)

        while stack:
            v = stack.pop()

            if (
                v in self.p.start_set or
                v in required
            ):
                continue

            required.add(v)

            if v in removed:
                boundary.add(v)
                continue

            rec = state.recipes.get(v)

            if rec is None:
                return None

            _, a, b = rec
            stack.append(a)
            stack.append(b)

        if not boundary:
            return None

        builder = Builder(
            self.p,
            self.rng,
            self.memory,
            self.donors,
            self.check,
            min(MAX_PROGRAM, self.best.cost + allowance),
            removed,
            state.recipes,
        )

        donor = None

        if mode == "crossover":
            donor = self.archive.diverse(
                state, self.rng
            ).recipes

        pivot_attempted = False
        changed = False

        # Reconstruct in the incumbent topological order. Every
        # surviving instruction gets only fully available operands.
        for v in state.order:
            if v not in required or v in builder.available:
                continue

            if v not in boundary:
                if not builder.add(v, state.recipes[v]):
                    return None
                continue

            if (
                not pivot_attempted and
                len(builder.pool) >= 2
            ):
                pivot_attempted = True

                if self.rng.random() < 0.65:
                    builder.make_pivot()

            old = state.recipes[v]
            mark = builder.mark()
            success = False

            if (
                donor and
                v in donor and
                donor[v] != old and
                self.rng.random() < 0.85
            ):
                success = builder.donor_recipe(v, donor, 96)

            if not success:
                builder.rollback(mark)

                depth = (
                    4 if mode in ("large", "target")
                    else 3
                )

                success = builder.synthesize(
                    v,
                    depth=depth,
                    avoid=old,
                )

            if not success:
                builder.rollback(mark)

                # Restore the old ancestry only as a fallback for
                # this boundary. Other boundaries may still change.
                success = builder.donor_recipe(
                    v, state.recipes, 128
                )

            if not success:
                return None

            if builder.recipes.get(v) != old:
                changed = True

        try:
            recipes, order = reachable_graph(
                self.p, builder.recipes, builder.order
            )
        except InvalidCandidate:
            return None

        if not changed and recipes == state.recipes:
            return None

        lower_bound = len(order)
        self.closest = min(self.closest, lower_bound)

        if lower_bound > self.best.cost + allowance:
            return None

        program = self.scheduler.compile(
            recipes,
            order,
            self.best.cost + allowance,
        )

        if program is None:
            self.stats["pressure_reject"] += 1
            return None

        # Every candidate entering the chain has a real, valid tape.
        decoded = self.p.decode(program)

        if decoded is None:
            self.stats["invalid_schedule"] += 1
            return None

        return State(program, recipes, order)

    def initial_reschedule(self):
        """
        Normalize a baseline containing dead instructions or
        unnecessary repeated materializations.
        """
        state = self.best

        program = self.scheduler.compile(
            state.recipes,
            state.order,
            state.cost,
        )

        if (
            program is not None and
            len(program) < state.cost and
            self.p.valid(program)
        ):
            candidate = State.from_program(self.p, program)
            self.emit(candidate)
            self.current = candidate
            self.archive.add(candidate, self.best.cost)

    def run(self):
        start = CLOCK()
        duration = max(0.0, self.deadline - start)

        modes = [
            "connected",
            "hub",
            "target",
            "large",
            "crossover",
        ]

        base_weights = [25, 22, 18, 18, 17]
        successes = collections.Counter()
        attempts = collections.Counter()

        last_epoch = -1
        last_restart = 0
        recent_signatures = collections.deque(maxlen=96)
        recent_set = set()

        try:
            self.initial_reschedule()

            while True:
                self.check()
                now = CLOCK()

                elapsed = now - start
                progress = min(
                    0.999999999,
                    elapsed / max(duration, 1e-9),
                )

                epoch_float = progress * self.epochs
                epoch = int(epoch_float)
                local = epoch_float - epoch

                if epoch != last_epoch:
                    last_epoch = epoch

                    print(
                        f"epoch={epoch + 1}/{self.epochs} "
                        f"pid={self.p.pid} "
                        f"current={self.current.cost} "
                        f"best={self.best.cost} "
                        f"steps={self.steps} "
                        f"archive={len(self.archive.items)}",
                        file=sys.stderr,
                        flush=True,
                    )

                    # Crucially: do not reset current, best, archive,
                    # memory or RNG at an epoch boundary.

                if now - self.last_checkpoint >= 90.0:
                    self.save()

                self.steps += 1

                stagnation = self.steps - self.last_best_step

                high = (2.2, 1.7, 2.5, 1.4)[epoch % 4]
                low = (0.10, 0.055, 0.09, 0.025)[epoch % 4]

                temperature = high * (low / high) ** local

                # Controlled reheating after long stagnation.
                if stagnation > 600 and local < 0.80:
                    temperature = max(
                        temperature,
                        0.55 + min(1.2, stagnation / 6000.0),
                    )

                allowance = min(
                    24,
                    max(3, int(4 + temperature * 5)),
                )

                intensity = (
                    0.75
                    + min(1.0, stagnation / 1800.0)
                    + 0.35 * (1.0 - local)
                )

                # A restart changes the active lineage, but does
                # not discard the best state or learned arithmetic.
                if (
                    stagnation > 350 and
                    self.steps - last_restart > 300
                ):
                    if self.rng.random() < 0.70:
                        self.current = self.archive.diverse(
                            self.current, self.rng
                        )
                    else:
                        self.current = self.best

                    last_restart = self.steps
                    self.stats["restarts"] += 1

                weights = []

                for m, w in zip(modes, base_weights):
                    # Mild adaptive weighting with nonzero exploration.
                    rate = (
                        successes[m] + 1
                    ) / (
                        attempts[m] + 10
                    )

                    weights.append(
                        w * (0.65 + 3.5 * rate)
                    )

                mode = self.rng.choices(
                    modes, weights=weights, k=1
                )[0]

                attempts[mode] += 1
                self.stats["attempt_" + mode] += 1

                try:
                    candidate = self.repair(
                        self.current,
                        mode,
                        intensity,
                        allowance,
                    )
                except (InvalidCandidate, RecursionError):
                    candidate = None

                if candidate is None:
                    self.stats["repair_fail"] += 1
                    continue

                self.stats["scheduled"] += 1

                if candidate.signature == self.current.signature:
                    continue

                delta = candidate.cost - self.current.cost

                # The main energy is EXACT EXECUTABLE LENGTH.
                # Novelty is a tie-breaking and exploration signal,
                # not a replacement for instruction count.
                novel = len(
                    candidate.values - self.current.values
                )

                self.stats["novel_values"] += novel

                if candidate.cost < self.best.cost:
                    self.emit(candidate)

                    self.archive.add(
                        candidate,
                        self.best.cost,
                    )

                    self.current = candidate
                    successes[mode] += 5
                    self.stats["accepted"] += 1

                    if CLOCK() + 0.1 < self.deadline:
                        self.save()

                    continue

                if candidate.cost <= self.best.cost + 6:
                    self.archive.add(
                        candidate,
                        self.best.cost,
                    )

                if delta < 0:
                    accept = True
                elif delta == 0:
                    accept = (
                        candidate.signature not in recent_set
                        or self.rng.random() < 0.12
                    )
                else:
                    novelty_bonus = min(0.30, novel * 0.012)

                    probability = math.exp(
                        -(delta - novelty_bonus)
                        / max(temperature, 1e-6)
                    )

                    accept = self.rng.random() < probability

                if not accept:
                    continue

                if len(recent_signatures) == recent_signatures.maxlen:
                    old = recent_signatures.popleft()
                    recent_set.discard(old)

                recent_signatures.append(
                    self.current.signature
                )
                recent_set.add(self.current.signature)

                self.current = candidate
                self.stats["accepted"] += 1

                if delta <= 0 or novel >= 3:
                    successes[mode] += 1

        except SearchExpired:
            pass

        # The caller provides an outer shutdown reserve.
        try:
            self.save()
        except OSError as exc:
            print(
                f"checkpoint error: {exc}",
                file=sys.stderr,
                flush=True,
            )

        stats = dict(self.stats)
        stats.update({
            "pid": self.p.pid,
            "steps": self.steps,
            "prior_steps": self.cumulative_steps,
            "best": self.best.cost,
            "current": self.current.cost,
            "archive": len(self.archive.items),
            "recipe_values": len(self.memory.by_value),
        })

        print(
            json.dumps(stats, separators=(",", ":")),
            file=sys.stderr,
            flush=True,
        )

        print(
            f"B {self.p.pid} {self.original} "
            f"{self.closest} {self.best.cost}",
            flush=True,
        )


def main():
    launched = CLOCK()

    parser = argparse.ArgumentParser()

    parser.add_argument("seconds", nargs="?", type=float, default=60.0)
    parser.add_argument("seed", nargs="?", type=int, default=1)
    parser.add_argument("workdir", nargs="?", default=".")
    parser.add_argument("legacy_mode", nargs="?", default="")

    parser.add_argument("--state", default="")
    parser.add_argument("--bank", default="")
    parser.add_argument("--archive", default="")
    parser.add_argument("--deadline", type=float, default=None)
    parser.add_argument("--epochs", type=int, default=4)

    args = parser.parse_args()

    if (
        not math.isfinite(args.seconds)
        or args.seconds < 0
        or args.epochs < 1
    ):
        parser.error("Invalid time budget or epoch count")

    deadline = launched + args.seconds

    if args.deadline is not None:
        deadline = min(deadline, args.deadline)

    # Reserve time for final checkpoint and protocol output.
    reserve = min(1.5, max(0.02, args.seconds * 0.01))
    deadline -= reserve

    puzzle, program, donors = parse_input()

    if CLOCK() >= deadline:
        n = len(program)
        print(f"B {puzzle.pid} {n} {n} {n}", flush=True)
        return

    solver = Annealer(
        puzzle=puzzle,
        program=program,
        donors=donors,
        seed=args.seed,
        deadline=deadline,
        epochs=args.epochs,
        state_path=args.state,
        bank_path=args.bank,
        archive_path=args.archive,
    )

    solver.run()


if __name__ == "__main__":
    main()
