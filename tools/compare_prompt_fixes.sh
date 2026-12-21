#!/bin/sh
# Run only the two pinned, reviewed ancestors and the working tree. No branch switch.
set -eu
cd "$(dirname "$0")/.."
root=$(pwd)
temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT
export TUG_TEST_HOST_DISCOVERY=0 TUG_TEST_VSCODE_WORKER=0
compare_probe() {
    revision=$1
    scenario=$2
    mkdir "$temp/$revision"
    git archive "$revision" src tests pyproject.toml > "$temp/tree.tar"
    tar -xf "$temp/tree.tar" -C "$temp/$revision"
    cp tests/prompt_probes.py "$temp/$revision/tests/"
    echo "Before $revision"
    (cd "$temp/$revision" && PYTHONPATH="$PWD/src" python3 tests/prompt_probes.py "$scenario")
    echo "Current checkout"
    PYTHONPATH="$root/src" python3 tests/prompt_probes.py "$scenario"
}
compare_probe b336cd54476a71789f3bc0b6e6cbf1ef771f3b30 fabricated-test
compare_probe 0d9f0295c387c7a2e27f911b1598779a205afd1c blocked-finding
