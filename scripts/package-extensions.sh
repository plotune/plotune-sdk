#!/bin/sh
# Builds the example extensions into the zips the Plotune marketplace installs: one zip per platform,
# plugin.json at the root, everything `run` needs inside (contract SPEC section 10).
#
#   scripts/package-extensions.sh            # writes dist/extensions/*.zip
#
# Needs: cargo with the x86_64-pc-windows-gnu target and x86_64-w64-mingw32-gcc, node >= 22.18 with npm,
# python3 >= 3.10 with pip, zip.  The version is the one in each example's plugin.json.
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
OUT="$ROOT/dist/extensions"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
rm -rf "$OUT"
mkdir -p "$OUT"

# Writes plugin.json from the example's one with another `run`.
manifest() { # <source plugin.json> <run as JSON array> <dest>
  node -e '
    const [src, run, dest] = process.argv.slice(1);
    const m = JSON.parse(require("fs").readFileSync(src, "utf8"));
    m.run = JSON.parse(run);
    require("fs").writeFileSync(dest, JSON.stringify(m, null, 2) + "\n");
  ' "$1" "$2" "$3"
}

pack() { # <stage dir> <zip name>
  (cd "$1" && zip -q -X -r "$OUT/$2" .)
  echo "$OUT/$2"
}

# plotune-fft (Rust): one native program per platform.
FFT="$ROOT/examples/fft-analyzer"
cargo build --quiet --release --locked --manifest-path "$FFT/Cargo.toml"
CARGO_TARGET_X86_64_PC_WINDOWS_GNU_LINKER=x86_64-w64-mingw32-gcc \
  cargo build --quiet --release --locked --manifest-path "$FFT/Cargo.toml" --target x86_64-pc-windows-gnu
for platform in linux-x64 windows-x64; do
  stage="$WORK/fft-$platform"
  mkdir -p "$stage"
  if [ "$platform" = linux-x64 ]; then
    cp "$FFT/target/release/plotune-fft-analyzer" "$stage/"
    manifest "$FFT/plugin.json" '["./plotune-fft-analyzer"]' "$stage/plugin.json"
  else
    cp "$FFT/target/x86_64-pc-windows-gnu/release/plotune-fft-analyzer.exe" "$stage/"
    manifest "$FFT/plugin.json" '["./plotune-fft-analyzer.exe"]' "$stage/plugin.json"
  fi
  cp "$FFT/README.md" "$ROOT/LICENSE" "$stage/"
  pack "$stage" "plotune-fft-$platform.zip"
done

# plotune-webhook (TypeScript): main.ts with the SDK and ws in node_modules; needs Node >= 22.18 on PATH.
HOOK="$ROOT/examples/webhook-receiver"
(cd "$ROOT/typescript" && npm ci --silent && npm pack --silent --pack-destination "$WORK" >/dev/null)
stage="$WORK/webhook"
mkdir -p "$stage"
cp "$HOOK/main.ts" "$HOOK/README.md" "$ROOT/LICENSE" "$stage/"
node -e '
  const p = JSON.parse(require("fs").readFileSync(process.argv[1], "utf8"));
  delete p.dependencies; delete p.scripts;
  require("fs").writeFileSync(process.argv[2], JSON.stringify(p, null, 2) + "\n");
' "$HOOK/package.json" "$stage/package.json"
(cd "$stage" && npm install --silent --omit=dev --no-package-lock --no-audit --no-fund "$WORK"/plotune-sdk-*.tgz)
manifest "$HOOK/plugin.json" '["node", "main.ts"]' "$stage/plugin.json"
pack "$stage" "plotune-webhook-any.zip"

# plotune-motor-sim (Python): main.py with the SDK and its dependencies beside it, so no venv and no
# download at the first start.  Python puts the script's folder first on sys.path.  websockets' C
# speedups are left out: it falls back to pure Python, so the same files work on every platform.
SIM="$ROOT/examples/panels"
deps="$WORK/sim-deps"
python3 -m pip install --quiet --disable-pip-version-check --no-compile --target "$deps" "$ROOT"
find "$deps" -name '*.so' -delete
find "$deps" -name '*.pyd' -delete
rm -rf "$deps/bin"
for platform in linux-x64 windows-x64; do
  stage="$WORK/sim-$platform"
  mkdir -p "$stage"
  cp -R "$deps/." "$stage/"
  cp "$SIM/main.py" "$SIM/README.md" "$ROOT/LICENSE" "$stage/"
  if [ "$platform" = linux-x64 ]; then
    manifest "$SIM/plugin.json" '["python3", "main.py"]' "$stage/plugin.json"
  else
    manifest "$SIM/plugin.json" '["python", "main.py"]' "$stage/plugin.json"
  fi
  pack "$stage" "plotune-motor-sim-$platform.zip"
done
