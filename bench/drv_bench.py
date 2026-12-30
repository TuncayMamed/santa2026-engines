#!/usr/bin/env python3
# arm D driver test: baseline vsa4eng.py vs vsa4eng_d.py (S-line reseed) on time-travel puzzles.
# argv: drv_bench.py <slice>/<nslices> <T> <seed>   — writes out/drv_<slice>.jsonl
import sys, os, json, subprocess, time

def main():
    slspec, T, seed = sys.argv[1], float(sys.argv[2]), int(sys.argv[3])
    sl, nsl = (int(x) for x in slspec.split('/'))
    rows = [json.loads(l) for l in open('bench/drv_data.jsonl', encoding='utf-8')]
    mine = [r for i, r in enumerate(rows) if i % nsl == sl]
    os.makedirs('out', exist_ok=True)
    fo = open(f'out/drv_{sl}.jsonl', 'w', encoding='utf-8')
    bins = os.path.abspath('bench/bin')
    for r in mine:
        for arm, eng in (('A', 'vsa4eng.py'), ('D', 'vsa4eng_d.py')):
            cmd = [sys.executable, os.path.join('farm', eng), str(int(T)), str(seed), bins]
            t0 = time.time()
            try:
                p = subprocess.run(cmd, input=r['p_inp'], capture_output=True, text=True, timeout=T + 180)
                out = p.stdout or ''
                err = (p.stderr or '')[-400:]
            except subprocess.TimeoutExpired as te:
                out = te.stdout or ''
                if isinstance(out, bytes): out = out.decode('utf-8', 'replace')
                err = 'TIMEOUT'
            rlines = [l for l in out.splitlines() if l.startswith('R ')]
            bline = next((l for l in reversed(out.splitlines()) if l.startswith('B ')), '')
            bn = r['plen']; closest = r['plen']
            if bline:
                try:
                    bp = bline.split(); closest = int(bp[3]); bn = int(bp[4])
                except Exception: pass
            rec = {'pid': r['pid'], 'arm': arm, 'refc': r['refc'], 'gap': r['gap'],
                   'plen': r['plen'], 'best': bn, 'closest': closest, 'improved': bn < r['plen'],
                   'nR': len(rlines), 'wall': round(time.time() - t0, 1), 'err': err}
            fo.write(json.dumps(rec) + '\n'); fo.flush()
            print(f"{r['pid']} arm{arm}: best {bn} (start {r['plen']}, gap {r['gap']}) R={len(rlines)} {rec['wall']}s", flush=True)
    fo.close()

if __name__ == '__main__':
    main()
