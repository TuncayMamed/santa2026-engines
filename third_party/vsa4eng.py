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
    reg = list(starts) + [0] * max(0, regs - len(starts))
    reg = reg[:regs]
    vals = []
    tset = set(targets)
    sset = set(starts)
    for ins in prog:
        op, a, b, c = ins
        va, vb = reg[a], reg[b]
        if op == '+': v = va + vb
        elif op == '-': v = va - vb
        elif op == '*': v = va * vb
        else:
            if vb == 0 or va % vb: return
            v = va // vb
        reg[c] = v
        vals.append(v)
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
        return  # compile fail — silent, boot log deyəcək

    tgts = sorted(set(targets))
    toks = [pid, L, ns, *starts, len(tgts), *tgts, len(uvals), *uvals]
    use_px = 0.12 if donors else 0.0
    if donors:
        toks.extend([len(donors), *donors])
    inp = ' '.join(map(str, toks)) + '\n'
    env = {**os.environ, 'VSA_STAGE': '1', 'VSA_CL': '18', 'VSA_CY': '2'}

    best_n = Lb
    roundi = 0
    while time.time() - t0 < T - 15:
        roundi += 1
        secs = min(12.0, max(4.0, (T - (time.time() - t0)) / 4))
        # param grid rotation: hər round fərqli anneal strategiyası, hər 5-ci dərin
        grid = [('1.2','0.05','0.60'), ('1.6','0.02','0.55'), ('0.9','0.08','0.65')]
        hi, lo, rb = grid[(roundi - 1) % 3]
        if roundi % 5 == 0:
            secs = min(60.0, max(20.0, (T - (time.time() - t0)) / 2))
            hi, lo, rb = '1.4', '0.01', '0.55'
        cmd = [vsa4, f'{secs:.1f}', str(seed + roundi * 97), hi, lo, rb, str(best_n), '10']
        if donors:
            cmd.append(str(use_px))
        try:
            r = subprocess.run(cmd, input=inp, text=True, capture_output=True,
                               env=env, timeout=secs + 30)
        except Exception:
            break
        improved = False
        for ln in (r.stdout or '').splitlines():
            if not ln.startswith('V '):
                continue
            pts = ln.split()
            try:
                c = int(pts[2])
                cand_vals = list(dict.fromkeys(int(x) for x in pts[3:]))
            except Exception:
                continue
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
                        improved = True
        if time.time() - t0 > T - 15:
            break
        if not improved and roundi > 40:
            break  # kifayətdir — boş fırlanma
    return

if __name__ == '__main__':
    main()
