#!/bin/sh
# Verify the wheel and sdist as independent base-only installations.
set -eu

if [ "$#" -ne 1 ]; then
    echo "Usage: $0 PYTHON_PATCH_VERSION (for example 3.13.14)" >&2
    exit 2
fi
python_version=$1
checkout=$(CDPATH= cd -P "$(dirname "$0")/.." && pwd)
smoke_python="$checkout/.venv/bin/python"
if [ ! -x "$smoke_python" ]; then
    echo "Run 'uv sync --locked --group dev' in the checkout first." >&2
    exit 2
fi

package_version=$("$smoke_python" -I - "$checkout/pyproject.toml" <<'PY'
import sys
import tomllib

with open(sys.argv[1], "rb") as project_file:
    print(tomllib.load(project_file)["project"]["version"])
PY
)

scratch=$(mktemp -d "${TMPDIR:-/tmp}/trino-package-artifacts.XXXXXX")
scratch=$(CDPATH= cd -P "$scratch" && pwd)
trap 'rm -rf "$scratch"' 0
trap 'exit 1' HUP INT TERM
mkdir "$scratch/home"

cd "$checkout"
uv export --quiet --locked --no-default-groups --no-emit-project \
    --format requirements-txt --output-file "$scratch/requirements.txt"
uv build --python "$python_version" --no-python-downloads --no-sources \
    --sdist --wheel --out-dir "$scratch/dist"

check_artifact() (
    kind=$1
    artifact=$2
    venv="$scratch/$kind"
    runtime="$venv/bin/python"
    echo "Checking $kind with Python $python_version"
    uv venv --python "$python_version" --no-python-downloads "$venv"
    uv pip install --python "$runtime" --require-hashes --no-deps \
        --requirements "$scratch/requirements.txt"
    uv pip install --python "$runtime" --no-deps "$artifact"
    uv pip check --python "$runtime"

    "$runtime" -I - "$python_version" <<'PY'
import platform
import sys
from importlib.metadata import distributions

assert platform.python_version() == sys.argv[1], platform.python_version()
installed = {entry.metadata["Name"].lower().replace("_", "-") for entry in distributions()}
unexpected = installed & {"pytest", "ruff", "mypy", "requests-kerberos", "requests-gssapi"}
assert not unexpected, sorted(unexpected)
PY

    env -i HOME="$scratch/home" PATH="$PATH" NO_PROXY=127.0.0.1,localhost \
        "$smoke_python" "$checkout/scripts/trino_installed_package_smoke.py" \
        --python "$runtime" --entrypoint "$venv/bin/just-another-mcp-trino" \
        --expected-version "$package_version"
)

# Import and launch from a directory that is outside the source checkout.
cd "$scratch"
set -- "$scratch/dist/"*.whl
if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
    echo "Expected exactly one wheel." >&2
    exit 1
fi
check_artifact wheel "$1"

set -- "$scratch/dist/"*.tar.gz
if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
    echo "Expected exactly one sdist." >&2
    exit 1
fi
check_artifact sdist "$1"
