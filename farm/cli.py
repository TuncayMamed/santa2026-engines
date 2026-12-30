""" santa2026 farm worker: fresh-program re-search over a slice of the puzzles.

    python -m farm.cli --puzzles data/puzzles.csv --base base/submission.csv --seeds base/seeds.jsonl.gz \
        --cuts data/cuts.csv --minutes 180 --seed 7 --slice 0/10 --out out

Writes out/improvements.jsonl.gz (strictly shorter, referee-validated programs), out/archive.jsonl.gz
(equal-length distinct programs, useful as later seeds) and out/summary.json.
Schedule (port of goodpjw2008's schedule8/17/20):
  1. fresh pass: puzzles whose public best changed in the last HOT days -> Atakan closure x3 settings,
     Atakan frontier x3 settings, the three seeded Wang Jakie strategies at 3000 rounds, from the best and
     from up to 8 near-length alternative programs;
  2. breadth: every puzzle of this slice in tiles of 40: both Atakan optimizers, the three seeded strategies
     at 4k rounds (one run started from an alternative lineage), the unseeded anneal and compact_rotate;
     every second tile also restarts Atakan frontier from an equal-length archive variant;
  3. deep: 20k rounds on the 10 hottest puzzles (slice 0 only), if time remains.
"""
import argparse
import csv
import datetime
import gzip
import json
ONE_LONG = {'v': False}
import os
import random
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from farm.common import load_puzzles, load_submission, replay  # noqa: E402
from farm.engines import Engines, compile_engines, AK_SETTINGS, SEEDED  # noqa: E402

WJ_SEED_SLACK = 3
FRESH_ROUNDS, BREADTH_ROUNDS, DEEP_ROUNDS = 3000, 4000, 20000
FRESH_WJ_CAP, TILE, DEEP_N = 30, 40, 10
CONCENTRATE_SLICES = 18  # slices below this focus all effort on hot/proven-gap puzzles (16-17: vsa5-opus engine experiment)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--puzzles", required=True)
    ap.add_argument("--base", required=True, help="id,program CSV with the current best programs")
    ap.add_argument("--seeds", default="", help="jsonl.gz seed bank: {k, len, src, p}")
    ap.add_argument("--cuts", default="", help="program pool cuts.csv (id, day, len0, len1, ...)")
    ap.add_argument("--focus", default="", help="puzzle ids file: fallback hot list when no cuts/lens data")
    ap.add_argument("--lens", default="", help="program pool lens_history.csv (per-day best lengths)")
    ap.add_argument("--minutes", type=float, default=180)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--slice", default="all", help="i/n: this worker takes the i-th of n parts of the breadth order")
    ap.add_argument("--out", default="out")
    ap.add_argument("--hot-days", type=int, default=3)
    a = ap.parse_args()
    # vsa5 experiment: slices >= CONCENTRATE_SLICES were scan-mode on proven-dead
    # engines (0 wins in 60k+ jobs). Reallocate them to the vsa5 deep-LNS engine.
    try:
        _si = int(str(a.slice).split('/')[0])
    except Exception:
        _si = -1
    if '/' in str(a.slice) and _si >= 18:
        print(f'[dispatch] slice {_si} -> vsa5-astra experimental engine', flush=True)
        from farm import cli5
        raise SystemExit(cli5.main())
    if '/' in str(a.slice) and 16 <= _si < 18:
        # v2 hybrid orchestrators: 16=opus (streaming Popen), 17=gemini (batch subprocess)
        eng = 'vsa5v2_opus.py' if _si == 16 else 'vsa5v2_gemini.py'
        print(f'[dispatch] slice {_si} -> v2 hybrid engine {eng} via cli4 path', flush=True)
        os.environ['VSA_ENG_FILE'] = eng
    os.makedirs(a.out, exist_ok=True)
    T0 = time.time()
    DEADLINE = T0 + a.minutes * 60
    LOG = []

    def log(s):
        s = "[%6.0fs] %s" % (time.time() - T0, s)
        LOG.append(s)
        print(s, flush=True)

    P = load_puzzles(a.puzzles)
    BEST = load_submission(a.base, P)
    if len(BEST) != len(P):
        missing = [k for k in P if k not in BEST]
        raise SystemExit("base submission incomplete: %d missing (%s...)" % (len(missing), missing[:3]))
    log("puzzles %d | base total %d | slice %s | seed %d | %.0f min | workers %d" % (
        len(P), sum(map(len, BEST.values())), a.slice, a.seed, a.minutes, os.cpu_count()))
    SEEDS = {k: [] for k in P}
    if a.seeds and os.path.exists(a.seeds):
        with gzip.open(a.seeds, "rt", encoding="utf-8") as f:
            for ln in f:
                r = json.loads(ln)
                if r["k"] in P and len(r["p"]) <= len(BEST[r["k"]]) + 12:
                    SEEDS[r["k"]].append(r["p"])
        log("seeds %d" % sum(map(len, SEEDS.values())))
    # ---- hot list: puzzles whose public best moved recently
    today = datetime.date.today()
    hot = []
    if a.cuts and os.path.exists(a.cuts):
        for r in csv.DictReader(open(a.cuts, encoding="utf-8-sig")):
            try:
                d = datetime.date.fromisoformat(r["day"].strip())
            except Exception:
                continue
            if (today - d).days <= a.hot_days and r["id"] in P:
                hot.append(r["id"])
        log("cuts: %d cuts in last %d days" % (len(hot), a.hot_days))
    if a.lens and os.path.exists(a.lens):
        rd = csv.reader(open(a.lens, encoding="utf-8-sig"))
        hdr = next(rd)
        days = [datetime.date.fromisoformat(h) for h in hdr[1:] if h[:2] == "20"]
        for row in rd:
            if row[0] not in P:
                continue
            vals = [int(x) if x.strip().lstrip("-").isdigit() else None for x in row[1:len(days) + 1]]
            recent = [v for v, d in zip(vals, days) if (today - d).days <= a.hot_days and v is not None]
            older = [v for v, d in zip(vals, days) if (today - d).days > a.hot_days and v is not None]
            if recent and older and min(recent) < min(older):
                hot.append(row[0])
    hot = [k for k in dict.fromkeys(hot) if k in BEST]
    if a.focus and os.path.exists(a.focus) and hot:
        # proven-gap həmişə daxildir — cuts/lens olsa da (frontier intel-in ən güclü siqnalı)
        for ln in open(a.focus, encoding="utf-8-sig"):
            pid = ln.strip().split(",")[0]
            if pid in BEST and pid not in hot:
                hot.append(pid)
        log("focus merged: %d total hot" % len(hot))
    if not hot and a.focus and os.path.exists(a.focus):
        for ln in open(a.focus, encoding="utf-8-sig"):
            pid = ln.strip().split(",")[0]
            if pid in BEST and pid not in hot:
                hot.append(pid)
        log("focus fallback: %d proven-gap puzzles" % len(hot))
    log("hot puzzles: %d" % len(hot))
    # ---- engines
    bins = compile_engines()
    if any(v is None for v in bins.values()):
        raise SystemExit("engine compile failed: %s" % [k for k, v in bins.items() if v is None])
    rnd = random.Random(a.seed)
    FOUND, ARCH, IMPR = {}, {k: set() for k in P}, []
    import threading as _th
    ACCEPT_LOCK = _th.Lock()

    def flush_improvements():
        # her win-den sonra derhal diske yaz — timeout/crash neticeleri itirmesin
        try:
            with gzip.open(os.path.join(a.out, "improvements.jsonl.gz"), "wt", encoding="utf-8") as f:
                for kk, pp in FOUND.items():
                    f.write(json.dumps({"k": kk, "len": len(pp), "p": pp}, separators=(",", ":")) + "\n")
        except Exception:
            pass
    KNOWN = {k: {json.dumps(p, separators=(",", ":")) for p in [BEST[k]] + SEEDS[k]} for k in P}

    class E(Engines):
        base = BEST

    eng = E(P, replay, bins, log)

    def accept(k, progs, tag):
        """Count referee-valid outputs: strictly shorter ones are improvements, near-length distinct ones archive."""
        gain = 0
        for prog in progs:
            n = replay(P[k], prog)
            if n is None:
                continue
            with ACCEPT_LOCK:
                cur = FOUND.get(k, BEST[k])
                if n < len(cur):
                    FOUND[k] = prog
                    IMPR.append((k, tag, len(BEST[k]), n))
                    gain += len(cur) - n
                    log("IMPROVED %s %d -> %d by %s" % (k, len(BEST[k]), n, tag))
                    flush_improvements()
                elif n <= len(cur) + 2:
                    key = json.dumps(prog, separators=(",", ":"))
                    if key not in KNOWN[k]:
                        KNOWN[k].add(key)
                        ARCH[k].add(key)
        return gain

    def key(p):
        return json.dumps(p, separators=(",", ":"))

    VSA_DIR = os.path.dirname(os.path.abspath(__file__))

    def collect_vals(k, prog):
        """programın bütün intermediate nəticələri (donor extraction) — referee semantikası ilə"""
        st, tg, L, R = P[k]
        regs = list(st) + [None] * (R - len(st))
        out = []
        for ins in prog:
            op, i, j, d = ins
            a, b = regs[i], regs[j]
            if a is None or b is None:
                return out
            if op == "+":
                v = a + b
            elif op == "-":
                v = a - b
            elif op == "*":
                v = a * b
            elif op == "/":
                if b == 0 or a % b:
                    return out
                v = a // b
            else:
                return out
            if not 1 <= v <= L:
                return out
            regs[d] = v
            out.append(v)
        return out

    OPUS_ELITES = {}

    def vsa4_job(k, budget, rep):
        """vsa4-deep: verified chain (vsa4 -> vsa_sched -> R-lines). Long contiguous annealing —
        evidence: wins need multi-core-hour sustained runs per puzzle."""
        budget = min(budget, DEADLINE - time.time() - 240)
        if budget < 600:
            log("vsa4 %s rep%d skipped: only %.0fs left" % (k, rep, budget))
            return
        st, tg, L, R = P[k]
        prog = FOUND.get(k, BEST[k])
        toks = ['P', k, len(st), *st, len(set(tg)), *sorted(set(tg)), L, R, len(prog)]
        for ins in prog:
            toks.extend([ins[0], ins[1], ins[2], ins[3]])

        donors = []
        seen = set(st) | set(tg)
        for sp in SEEDS.get(k, [])[:6]:
            for v in collect_vals(k, sp):
                if v not in seen and 1 <= v <= L:
                    donors.append(v)
                    seen.add(v)
        donors = donors[:400]
        if donors:
            toks.extend(['D', len(donors), *donors])
        # opus chaining: əvvəlki rep-lərin elite-lərini E-block ilə ötür (yalnız opus engine)
        if os.environ.get('VSA_ENG_FILE') and OPUS_ELITES.get(k):
            els = OPUS_ELITES[k][:6]
            toks.extend(['E', len(els)])
            for ep in els:
                toks.append(len(ep))
                for ein in ep:
                    toks.extend([ein[0], ein[1], ein[2], ein[3]])
        inp = ' '.join(map(str, toks)) + '\n'
        cmd = [sys.executable, os.path.join(VSA_DIR, os.environ.get('VSA_ENG_FILE', 'vsa4eng.py')), str(int(budget)),
               str(rnd.randrange(1, 2**31)), bins['_bindir']]
        if ONE_LONG['v']:
            cmd.append('1long')
        try:
            r = subprocess.run(cmd,
                               input=inp, capture_output=True, text=True, timeout=budget + 120)
        except subprocess.TimeoutExpired:
            eng.stats["fail"] += 1
            return
        except Exception as e:
            eng.stats["fail"] += 1
            log("vsa4 %s rep%d err: %s" % (k, rep, str(e)[:120]))
            return
        # engine self-diagnosis: stderr+stdout tail artifact-ə yaz (v2 debug)
        try:
            if os.environ.get('VSA_ENG_FILE') and (r.stderr or '').strip():
                with open(os.path.join(a.out, 'engine_stderr.log'), 'a', encoding='utf-8') as ef:
                    ef.write('=== %s rep%d ===
' % (k, rep))
                    ef.write((r.stderr or '')[-2000:] + '
')
        except Exception:
            pass
        out = r.stdout or ''
        try:
            if os.environ.get('VSA_ENG_FILE'):
                with open(os.path.join(a.out, 'engine_stdout_tail.log'), 'a', encoding='utf-8') as ef:
                    ef.write('=== %s rep%d len=%d ===
' % (k, rep, len(out)))
                    ef.write(out[-1500:] + '
')
        except Exception:
            pass
        lines = out.splitlines()
        i = 0
        progs = []
        while i < len(lines):
            t = lines[i].split()
            i += 1
            if len(t) < 4 or t[0] != 'R' or t[1] != k:
                continue
            try:
                n = int(t[3])
            except ValueError:
                continue
            pr = []
            ok = True
            for _ in range(n):
                if i >= len(lines):
                    ok = False
                    break
                s = lines[i].split()
                i += 1
                if len(s) < 4:
                    ok = False
                    break
                pr.append([s[0], int(s[1]), int(s[2]), int(s[3])])
            if ok and len(pr) == n:
                progs.append(pr)
        # opus chaining: A-line elite-lərini yığ (A pid len + len proqram sətri)
        if os.environ.get('VSA_ENG_FILE'):
            i2 = 0
            while i2 < len(lines):
                t2 = lines[i2].split()
                i2 += 1
                if len(t2) < 3 or t2[0] != 'A' or t2[1] != k:
                    continue
                try:
                    an = int(t2[2])
                except ValueError:
                    continue
                ap = []
                aok = True
                for _ in range(an):
                    if i2 >= len(lines):
                        aok = False
                        break
                    s2 = lines[i2].split()
                    i2 += 1
                    if len(s2) < 4:
                        aok = False
                        break
                    try:
                        ap.append([s2[0], int(s2[1]), int(s2[2]), int(s2[3])])
                    except ValueError:
                        aok = False
                        break
                if aok and len(ap) == an:
                    cur = OPUS_ELITES.setdefault(k, [])
                    sig = str(ap)[:400]
                    if all(str(x)[:400] != sig for x in cur):
                        cur.append(ap)
                        cur.sort(key=len)
                        del cur[6:]
        for bl in lines:
            bt = bl.split()
            if len(bt) == 5 and bt[0] == 'B' and bt[1] == k:
                try:
                    log("vsa4 %s rep%d depth: orig=%s closest=%s final=%s" % (k, rep, bt[2], bt[3], bt[4]))
                except Exception:
                    pass
        log("vsa4 %s rep%d done: %d R-lines, rc=%s err=%s" % (
            k, rep, len(progs), r.returncode, (r.stderr or '').strip()[-100:]))
        if r.returncode != 0:
            eng.stats["fail"] += 1
        accept(k, progs, 'vsa4')


    def alt_seeds(k):
        bk = key(BEST[k])
        c = [p for p in SEEDS[k] if len(p) <= len(BEST[k]) + WJ_SEED_SLACK and key(p) != bk]
        rnd.shuffle(c)
        return c[:8]

    def wj_job(name, k, rounds, variant):
        tapes = [BEST[k]] + alt_seeds(k)
        if variant and len(tapes) > 1:
            alt = rnd.choice(tapes[1:])
            tapes = [alt] + [t for t in tapes if t is not alt]
        timeout = max(300, rounds // 8)
        accept(k, eng.wj(name, k, rounds, rnd.randrange(1, 2**31), tapes if name in SEEDED else tapes[:1], timeout), name)

    def ak_job(engine, k, from_archive=False):
        start = None
        if from_archive and ARCH[k]:
            start = rnd.choice([json.loads(s) for s in ARCH[k] if len(json.loads(s)) == len(BEST[k])] or [None])
        accept(k, eng.ak(engine, k, rnd.choice(AK_SETTINGS[engine]), rnd.randrange(1, 2**31), timeout=600, start=start), engine)

    def fresh_pass(tag):
        if not hot:
            return
        focus, R = hot[:FRESH_WJ_CAP], max(1, min(4, 8 // max(1, len(hot) // 10)))
        jobs = [(lambda e=e, k=k: ak_job(e, k)) for e in AK_SETTINGS for _ in range(R) for k in hot]
        jobs += [(lambda n=n, k=k, r=r: wj_job(n, k, FRESH_ROUNDS, r % 2 == 1))
                 for n in SEEDED for r in range(R) for k in focus]
        eng.run(jobs, DEADLINE)
        log("%s fresh pass %d hot x%d: %s" % (tag, len(hot), R, eng.stats))

    rank = {k: i for i, k in enumerate(hot)}
    order = sorted(P, key=lambda k: (rank.get(k, 10**6), abs(len(BEST[k]) - 120)))
    si = sn = None
    if a.slice != "all":
        si, sn = (int(x) for x in a.slice.split("/"))
        order = order[si::sn]
    concentrate = bool(hot) and si is not None and si < CONCENTRATE_SLICES
    if concentrate:
        ONE_LONG['v'] = (si is not None and si < 8)
        order = hot[si::min(sn or CONCENTRATE_SLICES, CONCENTRATE_SLICES)] or list(hot)
        log("CONCENTRATE mode: slice %d vsa4-deep on %d/%d hot/proven-gap puzzles" % (si, len(order), len(hot)))
    else:
        log("scan mode: breadth slice %d puzzles" % len(order))
    if not concentrate:
        fresh_pass("A")
    cycle = 0
    while time.time() < DEADLINE:
        for i in range(0, len(order), TILE):
            if time.time() > DEADLINE:
                break
            sl = order[i:i + TILE]
            if concentrate:
                # vsa4-deep all-in: 30k+ wj/ak job null verib (frontier ölü) — sübutlu engine-ə
                # evidence-based büdcə: puzzle başına multi-core-hour sustained annealing
                VSA_DEEP_T = 70 * 60
                jobs = [(lambda k=k, rep=rep: vsa4_job(k, VSA_DEEP_T, rep)) for k in sl for rep in range(4)]
            else:
                jobs = [(lambda e=e, k=k, fa=(i // TILE) % 2 == 1: ak_job(e, k, fa)) for e in AK_SETTINGS for k in sl]
                jobs += [(lambda n=n, k=k, r=r: wj_job(n, k, BREADTH_ROUNDS, r % 2 == 0 or n == "wj_anneal_diverse"))
                         for n in SEEDED for r in range(2) for k in sl]
                jobs += [(lambda k=k: wj_job("wj_anneal", k, 1500, False)) for k in sl]
                jobs += [(lambda k=k: wj_job("wj_compact_rotate", k, 600, False)) for k in sl]
            eng.run(jobs, DEADLINE)
            log("breadth tile %d (%d-%d): %s | improved %d" % (cycle * 1000 + i // TILE, i, i + len(sl), eng.stats, len(FOUND)))
            if time.time() > DEADLINE:
                break
        if hot and not concentrate and si in (None, 0):
            deep = hot[:DEEP_N]
            jobs = [(lambda n=n, k=k: wj_job(n, k, DEEP_ROUNDS, True)) for n in ("wj_anneal_diverse", "wj_anneal_seeded") for k in deep]
            eng.run(jobs, DEADLINE)
            log("deep %dk on %d hottest: %s | improved %d" % (DEEP_ROUNDS // 1000, len(deep), eng.stats, len(FOUND)))
        cycle += 1
        if eng.stats["skip"] > 0:
            break
    summary = dict(seed=a.seed, slice=a.slice, minutes=a.minutes, improved=len(FOUND),
                   gain=sum(len(BEST[k]) - len(FOUND[k]) for k in FOUND), total=sum(len(FOUND.get(k, BEST[k])) for k in P),
                   stats=eng.stats, archive=sum(len(v) for v in ARCH.values()), elapsed=round(time.time() - T0), log=LOG[-40:])
    with gzip.open(os.path.join(a.out, "improvements.jsonl.gz"), "wt", encoding="utf-8") as f:
        for k, p in FOUND.items():
            f.write(json.dumps({"k": k, "len": len(p), "p": p}, separators=(",", ":")) + "\n")
    with gzip.open(os.path.join(a.out, "archive.jsonl.gz"), "wt", encoding="utf-8") as f:
        for k, v in ARCH.items():
            for s in sorted(v):
                f.write(json.dumps({"k": k, "p": json.loads(s)}, separators=(",", ":")) + "\n")
    json.dump(summary, open(os.path.join(a.out, "summary.json"), "w"), indent=1)
    log("DONE improved=%d gain=%d total=%d archive=%d" % (summary["improved"], summary["gain"], summary["total"], summary["archive"]))


if __name__ == "__main__":
    main()
