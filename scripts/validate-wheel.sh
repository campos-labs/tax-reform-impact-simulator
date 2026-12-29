#!/bin/sh
set -eu

python_version=$(cat .python-version)
work=$(mktemp -d /tmp/tax-reform-wheel.XXXXXXXX)
trap 'rm -rf -- "$work"' 0
trap 'exit 1' HUP INT TERM

uv build --out-dir "$work/dist"
uv export --locked --no-dev --no-emit-project --no-hashes \
  --format requirements.txt --output-file "$work/runtime-constraints.txt"

mkdir -p "$work/input/nfse_nacional" "$work/run"
cp examples/data/efd_contribuicoes_reference.txt "$work/input/"
cp examples/data/nfse_nacional/*.xml "$work/input/nfse_nacional/"
cp tests/wheel_smoke.py "$work/"
uv run --locked python scripts/nfse_december.py "$work/december"

cd "$work/run"
uv venv --python "$python_version" "$work/venv"
set -- "$work"/dist/*.whl
test "$#" -eq 1
test -f "$1"
sha256sum "$1"
uv pip install --python "$work/venv/bin/python" \
  --constraints "$work/runtime-constraints.txt" "$1"
"$work/venv/bin/python" -I "$work/wheel_smoke.py" "$work/input" --december "$work/december"
