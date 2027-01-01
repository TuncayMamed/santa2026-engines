#!/usr/bin/env python3
"""vsa4 engine driver — pv-protokol adapter.
stdin:  P pid ns starts... nt targets... L regs nprog + nprog instruction lines (run.py to_p format)
stdout: R pid oldlen newlen + program lines  (parse_pv format) — hər qazancda
loop:   T vaxt bitənə qədər seed rotate — vsa4 value-set axtarır, vsa_sched proqrama çevirir
"""
import sys, os, subprocess, time
from pathlib import Path

def main():
    t0 = time.time()
    args = sys.argv[1:]
    # argv: vsa4eng.py T seed workdir
    T = float(args[0]) if args else 60.0
    seed = int(args[1]) if len(args) > 1 else 1
    W = Path(args[2]) if len(args) > 2 else Path('.')

    raw = sys.stdin.read().split()
    # parse P-block: P pid ns s1..sn nt t1..tn L regs nprog, sonra nprog x 4 token
    assert raw[0] == 'P', 'bad header'
    pid = raw[1]
    i = 2
    ns = int(raw[i]); i += 1
    starts = [int(x) for x in raw[i:i+ns]]; i += ns
    nt = int(raw[i]); i += 1
    targets = [int(x) for x in raw[i:i+nt]]; i += nt
    L = int(raw[i]); regs = int(raw[i+1]); nprog = int(raw[i+2]); i += 3
    prog = []
    for _ in range(nprog):
        prog.append([raw[i], int(raw[i+1]), int(raw[i+2]), int(raw[i+3])])
        i += 4

    # replay — intermediates çıxar
    tset = set(targets)
    sset = set(starts)
    def replay_uv(pr):
        rg = list(starts) + [0] * max(0, regs - len(starts))
        rg = rg[:regs]
        out = []
        for ins in pr:
            op, a, b, c = ins
            va, vb = rg[a], rg[b]
            if op == '+': v = va + vb
            elif op == '-': v = va - vb
            elif op == '*': v = va * vb
            else:
                if vb == 0 or va % vb: return None
                v = va // vb
            rg[c] = v
            out.append(v)
        return out
    vals = replay_uv(prog)
    if vals is None:
        return
    uvals = [v for v in dict.fromkeys(vals) if v not in sset]
    Lb = len(prog)
    # optional donor block: qalan token-lər 'D n d1..dn'
    donors = []
    if i < len(raw) and raw[i] == 'D':
        nd = int(raw[i+1])
        donors = [int(x) for x in raw[i+2:i+2+nd] if int(x) <= L]
        donors = [d for d in dict.fromkeys(donors) if d not in sset and d not in tset and d not in set(uvals)][:500]

    vsa4 = str(W / 'vsa4')
    vsa_sched = str(W / 'vsa_sched')
    if not (os.path.exists(vsa4) and os.path.exists(vsa_sched)):
        print(f'vsa4eng: BINARY MISSING in {W}', file=sys.stderr, flush=True)
        sys.exit(1)

    tgts = sorted(set(targets))
    use_px = 0.12 if donors else 0.0
    def build_inp(uv):
        tk = [pid, L, ns, *starts, len(tgts), *tgts, len(uv), *uv]
        if donors:
            tk.extend([len(donors), *donors])
        return ' '.join(map(str, tk)) + '\n'
    inp = build_inp(uvals)
    env = {**os.environ, 'VSA_STAGE': '1', 'VSA_CL': '18', 'VSA_CY': '2', 'VSA_CASC': '1', 'VSA_HB': '3',}

    best_n = Lb
    best_prog = prog
    orig_n = Lb
    closest_c = Lb
    roundi = 0
    # budget-aware escalating rounds: annealer uzun kontinual run istəyir (12s cap ölümcül idi)
    one_long = len(sys.argv) > 4 and sys.argv[4] == '1long'
    if one_long and T >= 300:
        plan = [T * 0.88]   # tək kontinual dərin anneal — evidence: sustained hours lazımdır
    elif T >= 1200:
        plan = [T * 0.44, T * 0.44]   # 2 uzun kontinual anneal — qısa roundlar annealing-i öldürür
    elif T >= 300:
        plan = [T / 3.0, T / 3.0]
    else:
        plan = [max(20.0, T / 2.0)]
    def next_secs(ri):
        if ri <= len(plan):
            return plan[ri - 1]
        rem = T - (time.time() - t0) - 20.0
        return min(T / 3.0, max(20.0, rem / 2.0))
    alts = []  # arm D: distinct equal-length value-sets (S/Q lines)

    while time.time() - t0 < T - 25:
        roundi += 1
        secs = next_secs(roundi)
        if secs < 15 and roundi > len(plan):
            break
        grid = [('1.2','0.05','0.60'), ('1.6','0.02','0.55'), ('0.9','0.08','0.65')]
        hi, lo, rb = grid[(roundi - 1 + seed) % 3]
        if roundi % 4 == 0:
            hi, lo, rb = '1.4', '0.01', '0.55'
        cmd = [vsa4, f'{secs:.1f}', str(seed + roundi * 97), hi, lo, rb, str(best_n), '10']
        if donors:
            cmd.append(str(use_px))
        # vsa4 CPU-time ölçür, biz wall-clock öldürürük — yüklü runner-də böyük slack lazımdır
        try:
            r = subprocess.run(cmd, input=inp, text=True, capture_output=True,
                               env=env, timeout=secs * 1.5 + 60)
            out_txt = r.stdout or ''
        except subprocess.TimeoutExpired as te:
            out_txt = te.stdout or ''
            if isinstance(out_txt, bytes):
                out_txt = out_txt.decode('utf-8', 'replace')
        except Exception:
            break
        improved = False
        for ln in out_txt.splitlines():
            if ln.startswith(('Q ', 'S ')):
                try:
                    p = ln.split()
                    if len(p) - 3 == int(p[2]) and int(p[2]) <= best_n:
                        vals = [int(x) for x in p[3:]]
                        if vals not in alts:
                            alts.append(vals)
                except Exception:
                    pass
        for ln in out_txt.splitlines():
            if not ln.startswith('V '):
                continue
            pts = ln.split()
            try:
                c = int(pts[2])
                cand_vals = list(dict.fromkeys(int(x) for x in pts[3:]))
            except Exception:
                continue
            if c < closest_c:
                closest_c = c
            if c >= best_n:
                continue
            if time.time() - t0 > T - 14:
                break  # budget bitib — sched-ə vaxt qoyma
            vset = set(cand_vals)
            shared = [v for v in uvals if v in vset]
            rest = [v for v in cand_vals if v not in set(shared)]
            ordered = shared + rest
            stoks = [pid, L, ns, *starts, len(tgts), *tgts, len(ordered), *ordered, len(shared)]
            try:
                sr = subprocess.run([vsa_sched, '12.0', str(seed + roundi * 97 + 17), '48'],
                                    input=' '.join(map(str, stoks)) + '\n',
                                    text=True, capture_output=True, timeout=30)
            except Exception:
                continue
            for sln in (sr.stdout or '').splitlines():
                if sln.startswith('P ') and '|' in sln and 'BAD' not in sln:
                    t2 = sln.split('|', 1)[1].split()
                    if len(t2) % 4:
                        continue
                    cand = [[t2[k], int(t2[k+1]), int(t2[k+2]), int(t2[k+3])]
                            for k in range(0, len(t2), 4)]
                    if len(cand) < best_n:
                        # emit R-line — run.py verify edəcək
                        print(f'R {pid} {best_n} {len(cand)}', flush=True)
                        for ins in cand:
                            print(f'{ins[0]} {ins[1]} {ins[2]} {ins[3]}', flush=True)
                        best_n = len(cand)
                        best_prog = cand
                        improved = True
                        # intensification: yeni best-in intermediate-ləri ilə input-u yenilə
                        nv = replay_uv(cand)
                        if nv:
                            uvals = [v for v in dict.fromkeys(nv) if v not in sset]
                            inp = build_inp(uvals)
        if not improved and alts:
            # starvation fix: eyni uvals-dan təkrar başlamaq əvəzinə
            # tapılmış distinct equal-length state-lərdən birini rotating seç
            pick = alts[(seed + roundi) % len(alts)]
            nu = [v for v in dict.fromkeys(pick) if v not in sset]
            if nu:
                inp = build_inp(nu)
        elif improved:
            alts.clear()
        if time.time() - t0 > T - 20:
            break
    # telemetry: orijinal uzunluq, anneal-in gördüyü ən qısa estimate, final best
    print(f'B {pid} {orig_n} {closest_c} {best_n}', flush=True)
    return

if __name__ == '__main__':
    main()
