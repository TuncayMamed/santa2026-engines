#!/usr/bin/env python3
"""
Santa 2026 VSA5 farm driver.

Compatible command line:

    python -m farm.cli5 \
        --puzzles data/puzzles.csv \
        --base base/submission.csv \
        --seeds base/seeds.jsonl.gz \
        --cuts data/cuts.csv \
        --minutes 170 \
        --seed 1 \
        --slice 0/20 \
        --out out

Outputs:
    improvements.jsonl.gz
    archive.jsonl.gz
    summary.json
    state/*.json

Optional environment:
    FARM_ROUND_ID
    FARM_WORKERS
    FARM_STATE_DIR
    FARM_MAX_WAVES

No third-party packages or compiled engines required.
"""

import argparse
import ast
import collections
import csv
import datetime
import gzip
import hashlib
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path


CLOCK = time.monotonic
MAX_PROGRAM = 4096
ENGINE = Path(__file__).resolve().with_name("vsa5eng.py")


def stable_hash(*parts):
    h = hashlib.blake2b(digest_size=8)

    for value in parts:
        b = str(value).encode("utf-8")
        h.update(len(b).to_bytes(4, "little"))
        h.update(b)

    return int.from_bytes(h.digest(), "little")


def compact_json(value):
    return json.dumps(
        value,
        separators=(",", ":"),
        ensure_ascii=True,
    )


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, TypeError):
        return default


def atomic_write(path, writer):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp = tempfile.mkstemp(
        prefix=path.name + ".",
        dir=str(path.parent),
    )

    os.close(fd)

    try:
        writer(tmp)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def write_json(path, value, pretty=False):
    def writer(tmp):
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(
                value,
                f,
                indent=1 if pretty else None,
                separators=None if pretty else (",", ":"),
            )

    atomic_write(path, writer)


def write_jsonl_gz(path, records):
    def writer(tmp):
        with open(tmp, "wb") as raw:
            # Avoid embedding a random temporary filename and current
            # timestamp in the gzip header.
            with gzip.GzipFile(
                filename="",
                mode="wb",
                fileobj=raw,
                mtime=0,
                compresslevel=5,
            ) as f:
                for record in records:
                    f.write(
                        (compact_json(record) + "\n").encode("utf-8")
                    )

    atomic_write(path, writer)


def load_puzzles(path):
    puzzles = {}

    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            k = row["id"]

            starts = [
                int(v)
                for v in ast.literal_eval(row["starting_values"])
            ]

            targets = sorted(set(
                int(v)
                for v in ast.literal_eval(row["targets"])
            ))

            limit = int(row["value_limit"])
            regs = int(row["registers"])

            if k in puzzles:
                raise ValueError(f"Duplicate puzzle id: {k}")

            if (
                not starts or
                len(starts) > regs or
                regs < 1 or
                limit < 1
            ):
                raise ValueError(f"Invalid puzzle: {k}")

            puzzles[k] = (starts, targets, limit, regs)

    return puzzles


def replay(puzzle, program):
    """
    Independent referee, matching the supplied farm/common.py rules.
    """
    starts, targets, limit, regs_count = puzzle

    if (
        not isinstance(program, list)
        or len(program) > MAX_PROGRAM
    ):
        return None

    regs = list(starts) + [None] * (
        regs_count - len(starts)
    )

    missing = set(targets) - set(starts)

    for instruction in program:
        if (
            not isinstance(instruction, (list, tuple))
            or len(instruction) != 4
        ):
            return None

        op, i, j, d = instruction

        if not (
            type(i) is int and
            type(j) is int and
            type(d) is int and
            0 <= i < regs_count and
            0 <= j < regs_count and
            0 <= d < regs_count
        ):
            return None

        a, b = regs[i], regs[j]

        if a is None or b is None:
            return None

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

        if not 1 <= v <= limit:
            return None

        regs[d] = v
        missing.discard(v)

    return len(program) if not missing else None


def load_submission(path, puzzles):
    best = {}

    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            k = row.get("id")

            if k not in puzzles:
                continue

            try:
                program = json.loads(row["program"])
            except (ValueError, TypeError, KeyError):
                continue

            cost = replay(puzzles[k], program)

            if cost is None:
                continue

            if k not in best or cost < len(best[k]):
                best[k] = program

    return best


def collect_values(puzzle, program):
    """
    Called only on replay-validated programs.
    """
    starts, _, _, count = puzzle
    regs = list(starts) + [None] * (count - len(starts))

    result = []

    for op, i, j, d in program:
        a, b = regs[i], regs[j]

        if op == "+":
            v = a + b
        elif op == "-":
            v = a - b
        elif op == "*":
            v = a * b
        else:
            v = a // b

        regs[d] = v
        result.append(v)

    return result


def parse_slice(value):
    if value == "all":
        return 0, 1

    try:
        parts = value.split("/")

        if len(parts) != 2:
            raise ValueError()

        i, n = map(int, parts)
    except ValueError as exc:
        raise ValueError(
            f"Invalid slice {value!r}; expected i/n"
        ) from exc

    if n < 1 or not 0 <= i < n:
        raise ValueError(
            f"Invalid slice {value!r}; expected 0 <= i < n"
        )

    return i, n


def available_workers():
    configured = os.environ.get("FARM_WORKERS")

    if configured:
        n = int(configured)

        if n < 1:
            raise ValueError("FARM_WORKERS must be positive")

        return n

    try:
        n = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        n = os.cpu_count() or 1

    # Respect Linux cgroup CPU quotas where available.
    try:
        with open("/sys/fs/cgroup/cpu.max", encoding="ascii") as f:
            quota, period = f.read().strip().split()

        if quota != "max":
            allowed = max(1, int(quota) // int(period))
            n = min(n, allowed)

    except (OSError, ValueError, ZeroDivisionError):
        pass

    return max(1, n)


def round_identity():
    """
    Explicit round identity wins.

    GitHub run ID + attempt provides automatic round variation on CI.
    Outside CI the default is fixed, preserving local reproducibility.
    """
    explicit = os.environ.get("FARM_ROUND_ID")

    if explicit is not None:
        return explicit

    github_run = os.environ.get("GITHUB_RUN_ID")

    if github_run:
        return (
            github_run
            + ":"
            + os.environ.get("GITHUB_RUN_ATTEMPT", "1")
        )

    return "0"


def existing_file(path):
    return bool(path) and Path(path).is_file()


def collect_hot(args, puzzles):
    today = datetime.datetime.now(
        datetime.timezone.utc
    ).date()

    hot = []
    focus = []
    counts = collections.Counter()

    if existing_file(args.cuts):
        with open(
            args.cuts,
            encoding="utf-8-sig",
            newline="",
        ) as f:
            for row in csv.DictReader(f):
                k = row.get("id")

                if k not in puzzles:
                    continue

                try:
                    day = datetime.date.fromisoformat(
                        row["day"].strip()
                    )
                except (ValueError, KeyError, AttributeError):
                    continue

                age = (today - day).days

                if 0 <= age <= args.hot_days:
                    counts[k] += 1
                    hot.append(k)

    if existing_file(args.lens):
        with open(
            args.lens,
            encoding="utf-8-sig",
            newline="",
        ) as f:
            reader = csv.reader(f)
            header = next(reader, [])

            date_columns = []

            for index, name in enumerate(header[1:], 1):
                try:
                    day = datetime.date.fromisoformat(
                        name.strip()
                    )
                except ValueError:
                    continue

                date_columns.append((index, day))

            for row in reader:
                if not row or row[0] not in puzzles:
                    continue

                recent = []
                older = []

                for index, day in date_columns:
                    if index >= len(row):
                        continue

                    try:
                        value = int(row[index])
                    except ValueError:
                        continue

                    age = (today - day).days

                    if 0 <= age <= args.hot_days:
                        recent.append(value)
                    elif age > args.hot_days:
                        older.append(value)

                if recent and older and min(recent) < min(older):
                    hot.append(row[0])
                    counts[row[0]] += 1

    if existing_file(args.focus):
        with open(
            args.focus,
            encoding="utf-8-sig",
        ) as f:
            for line in f:
                k = line.strip().split(",")[0].strip()

                if k in puzzles:
                    focus.append(k)

    return (
        list(dict.fromkeys(hot)),
        list(dict.fromkeys(focus)),
        counts,
    )


def assign_puzzles(
    puzzles,
    best,
    hot,
    focus,
    counts,
    slice_index,
    slice_count,
    workers,
    seed,
    round_id,
    max_waves,
):
    """
    Construct a single global partition before selecting local jobs.

    Ownership is independent of round RNG and worker count.

    A slice with no hot puzzles receives only puzzles from its own
    cold partition. It never receives another slice's hot list.
    """
    focus_set = set(focus)
    hot_set = set(hot) | focus_set

    priority = sorted(
        hot_set,
        key=lambda k: (
            -int(k in focus_set),
            -counts[k],
            -len(best[k]),
            k,
        ),
    )

    cold = sorted(
        (k for k in puzzles if k not in hot_set),
        key=lambda k: (
            -len(best[k]),
            k,
        ),
    )

    # Assign cold puzzles in continuation of the global order.
    # This balances total ownership even when hot is not a
    # multiple of the number of slices.
    global_order = priority + cold
    owned = global_order[slice_index::slice_count]

    local_hot = [k for k in owned if k in hot_set]
    local_cold = [k for k in owned if k not in hot_set]

    def lottery(k):
        return stable_hash(
            "selection",
            seed,
            round_id,
            slice_index,
            k,
        )

    # Rotate the priority set across rounds when there are more
    # assigned puzzles than available deep-search slots.
    local_hot.sort(
        key=lambda k: (
            -int(k in focus_set),
            lottery(k),
        )
    )

    # Prefer longer independent/mixed opportunities approximately,
    # but retain some deterministic round-to-round exploration.
    local_cold.sort(
        key=lambda k: (
            -len(best[k]) // 25,
            lottery(k),
        )
    )

    capacity = workers * max_waves

    selected = local_hot[:capacity]

    # If there are fewer local hot puzzles than CPUs, fill idle
    # workers from this slice's own cold partition only.
    if len(selected) < workers:
        selected.extend(
            local_cold[:workers - len(selected)]
        )

    return selected, owned, local_hot


def read_seed_bank(path, selected, puzzles, best, deadline):
    bank = {k: [] for k in selected}

    if not existing_file(path):
        return bank

    seen = {k: set() for k in selected}

    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line_number, line in enumerate(f):
            if line_number % 256 == 0 and CLOCK() >= deadline:
                break

            try:
                row = json.loads(line)

                if not isinstance(row, dict):
                    continue

                k = row["k"]
                program = row["p"]

                if k not in bank:
                    continue

                if (
                    not isinstance(program, list)
                    or len(program) > len(best[k]) + 12
                ):
                    continue

                key = compact_json(program)

                if key in seen[k]:
                    continue

                if replay(puzzles[k], program) is None:
                    continue

                seen[k].add(key)
                bank[k].append(program)

            except (ValueError, KeyError, TypeError):
                continue

    return bank


def diverse_bank(puzzle, baseline, programs, limit=16):
    """
    Select alternative programs by intermediate-value distance,
    not merely by their file order or register names.
    """
    starts, targets, _, _ = puzzle
    excluded = set(starts) | set(targets)

    base_values = (
        set(collect_values(puzzle, baseline)) - excluded
    )

    candidates = []
    signatures = {frozenset(base_values)}

    for program in programs:
        values = frozenset(
            set(collect_values(puzzle, program)) - excluded
        )

        if values in signatures:
            continue

        signatures.add(values)
        candidates.append((program, values))

    retained = []
    reference = [frozenset(base_values)]

    while candidates and len(retained) < limit:
        def utility(item):
            program, values = item

            distance = min(
                len(values ^ other)
                / max(1, len(values | other))
                for other in reference
            )

            return (
                distance
                - 0.025 * (len(program) - len(baseline))
            )

        item = max(candidates, key=utility)
        candidates.remove(item)

        program, values = item
        retained.append(program)
        reference.append(values)

    return retained


def make_input(k, puzzle, program, alternatives):
    starts, targets, limit, regs = puzzle

    tokens = [
        "P", k,
        len(starts), *starts,
        len(targets), *targets,
        limit, regs, len(program),
    ]

    for ins in program:
        tokens.extend(ins)

    seen = set(starts) | set(targets)
    seen.update(collect_values(puzzle, program))

    donors = []

    for alternative in alternatives:
        for v in collect_values(puzzle, alternative):
            if v not in seen:
                donors.append(v)
                seen.add(v)

    if donors:
        tokens.extend(["D", len(donors), *donors])

    return " ".join(map(str, tokens)) + "\n"


class ProtocolReader:
    """
    Incremental parser for R/B protocol files.

    An improvement is delivered only after all its instruction
    lines have been received. Truncated tails are ignored.
    """

    def __init__(self, pid, path, on_program, on_depth):
        self.pid = pid
        self.path = Path(path)
        self.on_program = on_program
        self.on_depth = on_depth

        self.offset = 0
        self.pending = b""
        self.expected = None
        self.program = []

    def consume(self, line):
        fields = line.split()

        if not fields:
            return

        if fields[0] == "R":
            self.expected = None
            self.program = []

            if len(fields) != 4 or fields[1] != self.pid:
                return

            try:
                n = int(fields[3])
            except ValueError:
                return

            if not 0 <= n <= MAX_PROGRAM:
                return

            self.expected = n

            if n == 0:
                self.on_program(self.pid, [])
                self.expected = None

            return

        if fields[0] == "B":
            if (
                len(fields) == 5
                and fields[1] == self.pid
            ):
                try:
                    values = tuple(map(int, fields[2:]))
                except ValueError:
                    return

                self.on_depth(self.pid, values)

            return

        if self.expected is None:
            return

        if (
            len(fields) != 4 or
            fields[0] not in ("+", "-", "*", "/")
        ):
            self.expected = None
            self.program = []
            return

        try:
            instruction = [
                fields[0],
                int(fields[1]),
                int(fields[2]),
                int(fields[3]),
            ]
        except ValueError:
            self.expected = None
            self.program = []
            return

        self.program.append(instruction)

        if len(self.program) == self.expected:
            self.on_program(self.pid, self.program)
            self.expected = None
            self.program = []

    def poll(self):
        try:
            with open(self.path, "rb") as f:
                f.seek(self.offset)
                data = f.read()
                self.offset = f.tell()
        except FileNotFoundError:
            return

        if not data:
            return

        data = self.pending + data
        parts = data.split(b"\n")

        self.pending = parts.pop()

        for line in parts:
            self.consume(
                line.decode("utf-8", errors="replace")
            )


class Farm:
    def __init__(self, args, launched):
        self.args = args
        self.launched = launched
        self.deadline = launched + args.minutes * 60.0

        # Stop computation before the user's actual deadline.
        # The remaining time is for child shutdown and final output.
        total = args.minutes * 60.0

        self.reserve = min(
            15.0,
            max(0.25, total * 0.005),
            total * 0.25,
        )

        self.compute_deadline = self.deadline - self.reserve

        self.si, self.sn = parse_slice(args.slice)
        self.workers = available_workers()

        self.round_id = round_identity()

        self.max_waves = int(
            os.environ.get("FARM_MAX_WAVES", "1")
        )

        if self.max_waves < 1:
            raise ValueError(
                "FARM_MAX_WAVES must be positive"
            )

        self.out = Path(args.out).resolve()
        self.out.mkdir(parents=True, exist_ok=True)

        self.state_dir = Path(
            os.environ.get(
                "FARM_STATE_DIR",
                str(self.out / "state"),
            )
        ).resolve()

        self.state_dir.mkdir(parents=True, exist_ok=True)

        self.logs = collections.deque(maxlen=100)
        self.stats = collections.Counter()

        self.puzzles = {}
        self.best = {}

        self.found = {}
        self.archive = collections.defaultdict(dict)
        self.depth = {}
        self.job_stats = {}

        self.selected = []
        self.hot = []
        self.bank = {}
        self.running = {}

        self.interrupted = False

    def log(self, message):
        line = (
            f"[{CLOCK() - self.launched:8.1f}s] "
            f"{message}"
        )

        self.logs.append(line)
        print(line, flush=True)

    def checkpoint_path(self, k):
        name = f"{stable_hash('puzzle', k):016x}.json"
        return self.state_dir / name

    def improvements_records(self):
        for k in sorted(self.found):
            program = self.found[k]

            yield {
                "k": k,
                "len": len(program),
                "p": program,
            }

    def archive_records(self):
        for k in sorted(self.archive):
            current = self.found.get(k, self.best[k])

            for key in sorted(self.archive[k]):
                program = self.archive[k][key]

                if (
                    len(program) <= len(current) + 2
                    and program != current
                    and program != self.best[k]
                ):
                    yield {
                        "k": k,
                        "p": program,
                    }

    def flush_improvements(self):
        write_jsonl_gz(
            self.out / "improvements.jsonl.gz",
            self.improvements_records(),
        )

    def accept(self, k, program):
        """
        The parent process is the only writer of global result files,
        eliminating races between worker processes.
        """
        n = replay(self.puzzles[k], program)

        if n is None:
            self.stats["invalid"] += 1
            return False

        current = self.found.get(k, self.best[k])

        if n < len(current):
            if len(current) <= n + 2:
                self.archive[k][compact_json(current)] = current

            self.found[k] = program
            self.stats["wins"] += 1

            self.log(
                f"IMPROVED {k} "
                f"{len(current)} -> {n} "
                f"base={len(self.best[k])} "
                f"gain={len(self.best[k]) - n}"
            )

            self.flush_improvements()
            return True

        if (
            n <= len(current) + 2
            and program != current
            and program != self.best[k]
        ):
            self.archive[k][compact_json(program)] = program

        return False

    def on_depth(self, k, values):
        self.depth[k] = {
            "original": values[0],
            "closest_lower_bound": values[1],
            "best": values[2],
        }

    def stop_requested(self, signum, frame):
        self.interrupted = True

    def prepare(self):
        if not ENGINE.is_file():
            raise FileNotFoundError(
                f"Missing engine: {ENGINE}"
            )

        self.puzzles = load_puzzles(self.args.puzzles)
        self.best = load_submission(
            self.args.base,
            self.puzzles,
        )

        missing = [
            k for k in self.puzzles
            if k not in self.best
        ]

        if missing:
            raise ValueError(
                f"Base incomplete: {len(missing)} missing; "
                f"examples={missing[:5]}"
            )

        hot, focus, counts = collect_hot(
            self.args,
            self.puzzles,
        )

        self.selected, owned, self.hot = assign_puzzles(
            self.puzzles,
            self.best,
            hot,
            focus,
            counts,
            self.si,
            self.sn,
            self.workers,
            self.args.seed,
            self.round_id,
            self.max_waves,
        )

        self.log(
            f"puzzles={len(self.puzzles)} "
            f"base={sum(map(len, self.best.values()))} "
            f"slice={self.args.slice} "
            f"seed={self.args.seed} "
            f"round={self.round_id} "
            f"workers={self.workers}"
        )

        self.log(
            f"owned={len(owned)} "
            f"local_hot={len(self.hot)} "
            f"selected={len(self.selected)} "
            f"waves={self.max_waves} "
            f"ids={','.join(self.selected)}"
        )

        self.flush_improvements()

        write_jsonl_gz(
            self.out / "archive.jsonl.gz",
            [],
        )

        self.bank = read_seed_bank(
            self.args.seeds,
            self.selected,
            self.puzzles,
            self.best,
            self.compute_deadline,
        )

        for k in self.selected:
            if CLOCK() >= self.compute_deadline:
                break

            alternatives = self.bank[k]

            # Absorb independently verified strict public wins.
            for program in alternatives:
                if len(program) < len(
                    self.found.get(k, self.best[k])
                ):
                    self.accept(k, program)

            current = self.found.get(k, self.best[k])

            self.bank[k] = diverse_bank(
                self.puzzles[k],
                current,
                alternatives,
            )

        self.log(
            f"validated diverse seeds="
            f"{sum(map(len, self.bank.values()))}"
        )

    def launch(self, k, wave, wave_deadline, workdir):
        # Recompute the available wall budget immediately before
        # spawning instead of using a stale per-job allocation.
        remaining = wave_deadline - CLOCK()

        if remaining <= 0.15:
            self.stats["not_started"] += 1
            return False

        seed = stable_hash(
            "vsa5",
            self.args.seed,
            self.round_id,
            self.si,
            self.sn,
            k,
            wave,
        )

        ident = f"{stable_hash(k):016x}"

        input_path = workdir / f"{ident}.in"
        stdout_path = workdir / f"{ident}.out"
        stderr_path = workdir / f"{ident}.err"
        bank_path = workdir / f"{ident}.bank.json"
        archive_path = workdir / f"{ident}.archive.json"

        current = self.found.get(k, self.best[k])
        alternatives = self.bank.get(k, [])

        # A recovered current chain may differ from the incumbent.
        # Its checkpoint is restored inside the engine, where both
        # the fingerprint and each program are independently checked.
        input_path.write_text(
            make_input(
                k,
                self.puzzles[k],
                current,
                alternatives,
            ),
            encoding="utf-8",
        )

        write_json(bank_path, alternatives)

        remaining = wave_deadline - CLOCK()

        if remaining <= 0.1:
            self.stats["not_started"] += 1
            return False

        cmd = [
            sys.executable,
            "-u",
            str(ENGINE),
            f"{remaining:.6f}",
            str(seed),
            str(workdir),
            "--epochs", "4",
            "--deadline", f"{wave_deadline:.9f}",
            "--state", str(self.checkpoint_path(k)),
            "--bank", str(bank_path),
            "--archive", str(archive_path),
        ]

        env = os.environ.copy()
        env["PYTHONHASHSEED"] = "0"

        with open(input_path, "rb") as fin, \
             open(stdout_path, "wb") as fout, \
             open(stderr_path, "wb") as ferr:

            process = subprocess.Popen(
                cmd,
                stdin=fin,
                stdout=fout,
                stderr=ferr,
                env=env,
                start_new_session=(os.name == "posix"),
            )

        reader = ProtocolReader(
            k,
            stdout_path,
            self.accept,
            self.on_depth,
        )

        self.running[k] = {
            "process": process,
            "reader": reader,
            "stderr": stderr_path,
            "archive": archive_path,
            "start": CLOCK(),
            "deadline": wave_deadline,
            "seed": seed,
            "wave": wave,
            "killed": False,
        }

        self.stats["started"] += 1

        self.log(
            f"START {k} wave={wave} "
            f"budget={remaining:.1f}s "
            f"epochs=4 seed={seed} "
            f"base={len(current)} "
            f"alternatives={len(alternatives)}"
        )

        return True

    def terminate(self, child):
        process = child["process"]

        if process.poll() is not None:
            return

        child["killed"] = True

        try:
            # There are no compiler or scheduler subprocesses, but
            # process-group termination also protects future extensions.
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()

        except ProcessLookupError:
            pass

    def finish(self, k):
        child = self.running.pop(k)
        proc = child["process"]

        child["reader"].poll()

        returncode = proc.poll()

        if returncode is None:
            self.terminate(child)

            try:
                returncode = proc.wait(
                    timeout=min(
                        0.25,
                        max(0.0, self.deadline - CLOCK()),
                    )
                )
            except subprocess.TimeoutExpired:
                returncode = None

        # Capture any complete records written just before exit.
        child["reader"].poll()

        archive = read_json(child["archive"], [])

        if isinstance(archive, list):
            for program in archive:
                self.accept(k, program)

        # A checkpoint may contain an improvement written before
        # stdout was externally interrupted. Validate it independently.
        state = read_json(self.checkpoint_path(k), {})

        if isinstance(state, dict):
            program = state.get("best")

            if isinstance(program, list):
                self.accept(k, program)

        try:
            with open(
                child["stderr"],
                "rb",
            ) as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 16384))
                tail = f.read().decode(
                    "utf-8",
                    errors="replace",
                )
        except OSError:
            tail = ""

        telemetry = {}

        for line in reversed(tail.splitlines()):
            try:
                parsed = json.loads(line)
            except ValueError:
                continue

            if isinstance(parsed, dict) and parsed.get("pid") == k:
                telemetry = parsed
                break

        elapsed = CLOCK() - child["start"]

        self.job_stats[k] = {
            "seed": child["seed"],
            "wave": child["wave"],
            "elapsed": round(elapsed, 3),
            "returncode": returncode,
            "killed": child["killed"],
            "telemetry": telemetry,
        }

        if child["killed"]:
            self.stats["timeout"] += 1
        elif returncode != 0:
            self.stats["fail"] += 1
        else:
            self.stats["done"] += 1

        self.log(
            f"END {k} wall={elapsed:.1f}s "
            f"rc={returncode} "
            f"steps={telemetry.get('steps', '?')} "
            f"scheduled={telemetry.get('scheduled', 0)} "
            f"accepted={telemetry.get('accepted', 0)} "
            f"best={len(self.found.get(k, self.best[k]))}"
        )

        if returncode not in (0, None) and not child["killed"]:
            self.log(
                f"ERROR {k}: {tail.strip()[-600:]}"
            )

    def monitor_wave(self, wave_deadline):
        while self.running:
            now = CLOCK()

            if (
                self.interrupted or
                now >= wave_deadline or
                now >= self.compute_deadline
            ):
                for child in self.running.values():
                    self.terminate(child)

                for k in list(self.running):
                    self.finish(k)

                return

            finished = []

            for k, child in list(self.running.items()):
                child["reader"].poll()

                if child["process"].poll() is not None:
                    finished.append(k)

            for k in finished:
                self.finish(k)

            if not self.running:
                break

            remaining = min(
                wave_deadline,
                self.compute_deadline,
            ) - CLOCK()

            if remaining > 0:
                time.sleep(min(0.25, remaining))

    def run_search(self):
        if not self.selected:
            self.log(
                "No puzzles owned by this slice; exiting cleanly"
            )
            return

        waves = [
            self.selected[i:i + self.workers]
            for i in range(
                0,
                len(self.selected),
                self.workers,
            )
        ]

        with tempfile.TemporaryDirectory(
            prefix="vsa5-"
        ) as tmp:
            workdir = Path(tmp)

            for wave_number, puzzles in enumerate(waves, 1):
                if self.interrupted:
                    break

                remaining = self.compute_deadline - CLOCK()

                if remaining <= 0.2:
                    break

                waves_left = len(waves) - wave_number + 1

                wave_deadline = min(
                    self.compute_deadline,
                    CLOCK() + remaining / waves_left,
                )

                self.log(
                    f"WAVE {wave_number}/{len(waves)} "
                    f"jobs={len(puzzles)} "
                    f"budget={wave_deadline - CLOCK():.1f}s"
                )

                for k in puzzles:
                    if (
                        self.interrupted or
                        CLOCK() >= wave_deadline
                    ):
                        break

                    try:
                        self.launch(
                            k,
                            wave_number,
                            wave_deadline,
                            workdir,
                        )

                    except (OSError, ValueError) as exc:
                        self.stats["fail"] += 1
                        self.log(
                            f"LAUNCH ERROR {k}: {exc}"
                        )

                self.monitor_wave(wave_deadline)

                if self.interrupted:
                    break

                # No tiles, no unbounded breadth loop, no retry-spin.

    def finalize(self):
        for child in list(self.running.values()):
            self.terminate(child)

        for k in list(self.running):
            self.finish(k)

        self.flush_improvements()

        archive_records = list(self.archive_records())

        write_jsonl_gz(
            self.out / "archive.jsonl.gz",
            archive_records,
        )

        gain = sum(
            len(self.best[k]) - len(program)
            for k, program in self.found.items()
        )

        baseline = sum(map(len, self.best.values()))

        summary = {
            "engine": "vsa5",
            "seed": self.args.seed,
            "round_id": self.round_id,
            "slice": self.args.slice,
            "minutes": self.args.minutes,
            "workers": self.workers,
            "selected": self.selected,
            "local_hot": len(self.hot),
            "improved": len(self.found),
            "gain": gain,
            "baseline": baseline,
            "total": baseline - gain,
            "archive": len(archive_records),
            "stats": dict(self.stats),
            "depth": self.depth,
            "jobs": self.job_stats,
            "elapsed": round(CLOCK() - self.launched, 3),
            "interrupted": self.interrupted,
            "log": list(self.logs)[-40:],
        }

        write_json(
            self.out / "summary.json",
            summary,
            pretty=True,
        )

        self.log(
            f"DONE improved={len(self.found)} "
            f"gain={gain} total={baseline - gain} "
            f"archive={len(archive_records)} "
            f"elapsed={CLOCK() - self.launched:.1f}s"
        )

    def run(self):
        old_handlers = {}

        for sig in (signal.SIGINT, signal.SIGTERM):
            old_handlers[sig] = signal.signal(
                sig,
                self.stop_requested,
            )

        try:
            self.prepare()

            if (
                not self.interrupted
                and CLOCK() < self.compute_deadline
            ):
                self.run_search()

        finally:
            try:
                if self.best:
                    self.finalize()
                else:
                    for child in self.running.values():
                        self.terminate(child)
            finally:
                for sig, handler in old_handlers.items():
                    signal.signal(sig, handler)


def parse_args():
    parser = argparse.ArgumentParser()

    parser.add_argument("--puzzles", required=True)

    parser.add_argument(
        "--base",
        required=True,
        help="id,program CSV containing the incumbent bank",
    )

    parser.add_argument(
        "--seeds",
        default="",
        help="jsonl.gz seed bank: {k,len,src,p}",
    )

    parser.add_argument(
        "--cuts",
        default="",
        help="Recent public improvements CSV",
    )

    parser.add_argument("--focus", default="")
    parser.add_argument("--lens", default="")

    parser.add_argument(
        "--minutes",
        type=float,
        default=180.0,
    )

    parser.add_argument(
        "--seed",
        type=int,
        default=1,
    )

    parser.add_argument(
        "--slice",
        default="all",
    )

    parser.add_argument(
        "--out",
        default="out",
    )

    parser.add_argument(
        "--hot-days",
        type=int,
        default=3,
    )

    args = parser.parse_args()

    if not math.isfinite(args.minutes) or args.minutes <= 0:
        parser.error("--minutes must be finite and positive")

    if args.hot_days < 0:
        parser.error("--hot-days must be nonnegative")

    try:
        parse_slice(args.slice)
    except ValueError as exc:
        parser.error(str(exc))

    return args


def main():
    launched = CLOCK()
    args = parse_args()

    try:
        farm = Farm(args, launched)
        farm.run()

    except (ValueError, OSError) as exc:
        print(
            f"FATAL: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
