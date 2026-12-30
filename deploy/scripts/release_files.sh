#!/usr/bin/env bash
set -euo pipefail
cd -- "${1:?source directory required}"
shopt -s nullglob
files=(
  requirements.txt project.toml pyproject.toml uv.lock
  app/*.py scripts/*.py scripts/news/*.py scripts/news/providers/*.py references/*.md
  config/{agents,production,quant,rag,realtime_valuation,retention,review,settings,simulation,strategy}.toml
  config/{benchmark_mappings,historical_replay_trust,market_overrides,trading_calendar}.json
  config/{portfolio,portfolio_definition,watchlist}.example.json config/llm.example.toml
  deploy/scripts/*.sh deploy/systemd/okra-*.{service,timer} deploy/env/okra.env.example
  deploy/README.md deploy/caddy/Caddyfile.example deploy/cloudflared/config.example.yml
)
if [[ "${2:-0}" == 1 ]]; then
  shopt -s globstar
  files+=(frontend/{index.html,package.json,package-lock.json,tsconfig.json,vite.config.ts}
          frontend/{tailwind,postcss}.config.js frontend/public/favicon.svg
          frontend/src/**/*.{ts,tsx,css})
fi
for path in "${files[@]}"; do
  [[ -f "$path" && ! -L "$path" && "$path" != *$'\n'* ]] || continue
  [[ "$(realpath -e -- "$path")" == "$(pwd -P)/$path" ]] || continue
  printf '%s\n' "$path"
done
