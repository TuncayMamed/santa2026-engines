#!/usr/bin/env bash
# Pull the inputs a farm worker needs through the Kaggle API (no competition data is stored in this repo).
#   farm/fetch.sh [DEST]
# KAGGLE_API_TOKEN is either the content of kaggle.json ({"username":..,"key":..}) or "username:key".
set -euo pipefail
DEST="${1:-data}"
mkdir -p "$DEST/base" "$HOME/.kaggle"
if [[ -n "${KAGGLE_API_TOKEN:-}" ]]; then
  if [[ "$KAGGLE_API_TOKEN" == KGAT_* ]]; then printf '%s' "$KAGGLE_API_TOKEN" > "$HOME/.kaggle/access_token"
  elif [[ "$KAGGLE_API_TOKEN" == \{* ]]; then printf '%s' "$KAGGLE_API_TOKEN" > "$HOME/.kaggle/kaggle.json"
  else IFS=: read -r u k <<< "$KAGGLE_API_TOKEN"; printf '{"username":"%s","key":"%s"}\n' "$u" "$k" > "$HOME/.kaggle/kaggle.json"; fi
  chmod 600 "$HOME/.kaggle/kaggle.json" "$HOME/.kaggle/access_token" 2>/dev/null || true
fi
python3 -m pip install -q --disable-pip-version-check kaggle >/dev/null
K="python3 -m kaggle"
# 429 rate-limit müdafiəsi: 20 paralel slice eyni anda vurmasın + retry backoff
sleep $((RANDOM % 40))
retry() { local i; for i in 1 2 3 4 5; do "$@" && return 0; echo "retry $i: $*"; sleep $((i*25 + RANDOM % 15)); done; return 1; }
retry $K competitions download -c santa-2026 -f puzzles.csv -p "$DEST" --unzip
# base: bizim avto-yenilənən dataset ən təzə bankı verir (123,59x); kernel output fallback
retry $K datasets download tuncaymamedov/santa2026-rustwalk -f submission.csv -p "$DEST/base" --unzip   || retry $K kernels output "${MERGE_KERNEL:-gamerdsinghvi/santa-2026-triwalk-live-annealing-lb-123-596}" -p "$DEST/base"
$K datasets download georgymamarin/santa-2026-two-program-lineages -f bank.csv -p "$DEST" --unzip && mv "$DEST/bank.csv" "$DEST/geo_bank.csv" || echo "geo bank missing, seeds skipped"
python3 -m farm.make_seeds "$DEST" 2>/dev/null || echo "seed build skipped"
if [ ! -f "$DEST/base/seeds.jsonl.gz" ]; then
  retry $K kernels output "${MERGE_KERNEL:-gamerdsinghvi/santa-2026-triwalk-live-annealing-lb-123-596}" -p "$DEST/base" 2>/dev/null || echo "kernel seeds fallback skipped"
fi
$K datasets download goodpjw2008/santa-2026-dag-lns-programs -f cuts.csv -p "$DEST" --unzip || echo "optional cuts missing, continuing"
$K datasets download goodpjw2008/santa-2026-dag-lns-programs -f lens_history.csv -p "$DEST" --unzip || echo "optional dataset missing, continuing"
ls -la "$DEST" "$DEST/base"
