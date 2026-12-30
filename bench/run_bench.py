"""benchmark runner: slice i/N — hər runner bench_data-nın bir hissəsini × arms × seeds qaçır."""
import json, os, subprocess, sys, time

def parse_best(txt):
    best = None
    for ln in txt.splitlines():
        if ln.startswith('V '):
            n = int(ln.split()[2])
            if best is None or n < best:
                best = n
    return best

def parse_z(txt):
    for ln in txt.splitlines():
        if ln.startswith('Z '):
            return ln.strip()
    return ''

ARMS = {
    'A': {'VSA_SA': '2', 'VSA_CY': '2'},   # baseline observe (search untouched)
    'B': {'VSA_SA': '1', 'VSA_CY': '2'},   # SA on
    'C': {'VSA_SA': '1', 'VSA_CY': '2', 'VSA_SAF': '0'},  # SA literal brief (full-run)
    'E': {'VSA_SA': '2', 'VSA_CY': '6'},   # config-only: more reheats
}

def main():
    slice_spec = sys.argv[1]          # "i/N"
    secs = int(sys.argv[2]) if len(sys.argv) > 2 else 300
    seeds = [int(s) for s in (sys.argv[3].split(',') if len(sys.argv) > 3 else ['101'])]
    i, n = map(int, slice_spec.split('/'))
    rows = [json.loads(l) for l in open('bench/bench_data.jsonl')]
    mine = [r for k, r in enumerate(rows) if k % n == i]
    env0 = {'VSA_STAGE': '1', 'VSA_CL': '18'}
    jobs = []
    for r in mine:
        for arm, cfg in ARMS.items():
            for seed in seeds:
                env = dict(os.environ); env.update(env0); env.update({k: str(v) for k, v in cfg.items()})
                args = ['./bench/vsa4_sa', str(secs), str(seed), '1.2', '0.05', '0.60', str(r['refc']), '10']
                jobs.append((r, arm, seed, args, env))
    def run1(j):
        r, arm, seed, args, env = j
        try:
            pr = subprocess.run(args, input=r['inp'], capture_output=True, text=True,
                                timeout=secs + 120, env=env)
            best = parse_best(pr.stdout)
            return {'pid': r['pid'], 'arm': arm, 'seed': seed, 'refc': r['refc'],
                    'l_cur': r['l_cur'], 'gap': r['gap'], 'best': best,
                    'win': best is not None and best < r['refc'],
                    'z': parse_z(pr.stdout)}
        except subprocess.TimeoutExpired:
            return {'pid': r['pid'], 'arm': arm, 'seed': seed, 'refc': r['refc'],
                    'l_cur': r['l_cur'], 'gap': r['gap'], 'best': None, 'win': False, 'z': '', 'err': 'timeout'}
    out = []
    t0 = time.time()
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as ex:
        for res in ex.map(run1, jobs):
            out.append(res)
            print(f"{res['pid']} {res['arm']} s{res['seed']}: best={res['best']} win={res['win']} ({time.time()-t0:.0f}s)", flush=True)
    os.makedirs('out', exist_ok=True)
    with open(f'out/bench_results_{i}.json', 'w') as f:
        json.dump(out, f)
    print(f'slice {i}: {len(out)} runs done in {time.time()-t0:.0f}s')

if __name__ == '__main__':
    main()
