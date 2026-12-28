"""seeds.jsonl.gz builder: georgymamarin bank.csv alternates, replay-validated."""
import csv, gzip, json, os, sys
from farm.common import load_puzzles, replay, load_submission

def main(data="data"):
    P = load_puzzles(os.path.join(data, "puzzles.csv"))
    BEST = load_submission(os.path.join(data, "base", "submission.csv"), P)
    bank = os.path.join(data, "geo_bank.csv")
    if not os.path.exists(bank):
        print("geo_bank.csv missing, no seeds")
        return
    rows = {}
    csv.field_size_limit(1 << 30)
    with open(bank, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            k = r.get("id", "")
            if k not in P or k not in BEST:
                continue
            try:
                p = json.loads(r["program"])
            except Exception:
                continue
            if isinstance(p, list):
                rows.setdefault(k, []).append(p)
    out = os.path.join(data, "base", "seeds.jsonl.gz")
    nseeds = 0
    with gzip.open(out, "wt", encoding="utf-8") as gz:
        for k, cands in rows.items():
            bk = json.dumps(BEST[k], separators=(",", ":"))
            good, seen = [], {bk}
            for p in sorted(cands, key=len):
                if len(p) > len(BEST[k]) + 12:
                    continue
                key = json.dumps(p, separators=(",", ":"))
                if key in seen:
                    continue
                if replay(P[k], p) != len(p):
                    continue
                seen.add(key)
                good.append(p)
                if len(good) >= 8:
                    break
            for p in good:
                gz.write(json.dumps({"k": k, "p": p}, separators=(",", ":")) + chr(10))
                nseeds += 1
    print("seeds written:", nseeds)

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data")
