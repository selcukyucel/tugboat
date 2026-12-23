#!/usr/bin/env python3
"""Run Host parity checks locally without starting installed coding hosts."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
GROUPS = {
    "contracts": (
        "test_promptcontracts test_promptflow test_loop "
        "test_team_repo.CheckTests.test_team_skill_contract_diagnostics_and_legacy_warning"
    ),
    "files": (
        "test_layers test_configlock test_layersync test_layerinit test_layersetup test_initstate "
        "test_onboarding test_onboarding_release test_recommendation test_guided_offline test_customise "
        "test_readme_start test_walkthrough test_setup_docs test_configexplain test_codex_inventory "
        "test_hostfiles test_analysis test_doctor test_remove test_taskreport test_tracker_workflows test_bootstrap_classify"
    ),
    "reviews": (
        "test_reviewplan test_securityreview test_acceptanceverify test_acceptance_evidence "
        "test_checkrun.RunTests test_checkrun_android test_delegation test_reviewhost test_checkpoint "
        "test_candidate_trace test_qapack test_codexreview test_claudereview test_copilotreview "
        "test_vscodereview test_offline_workers"
    ),
    "evaluation": "test_prompt_eval test_prompt_live test_guidance test_investigation test_reviewcontract",
}
HOST_FLAGS = ("TUG_TEST_HOST_DISCOVERY", "TUG_TEST_COPILOT_SESSION", "TUG_TEST_VSCODE", "TUG_TEST_VSCODE_WORKER")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", action="append", choices=GROUPS, help="run only this group; repeat to select more")
    parser.add_argument("--list", action="store_true", help="list groups without running checks")
    parser.add_argument("--output", type=Path, help="evaluation report directory; default: a new temporary directory")
    parser.add_argument("--baseline", type=Path, help="compare evaluation with this compatible saved report")
    args = parser.parse_args(argv)
    if args.list:
        for name, tests in GROUPS.items():
            print(f"{name}: {tests}")
        return 0
    groups = list(dict.fromkeys(args.group or GROUPS))
    if args.baseline and "evaluation" not in groups:
        parser.error("--baseline requires the evaluation group")
    if any(name in groups for name in ("reviews", "evaluation")) and not shutil.which("node"):
        print("Node.js is required for the offline review worker fixtures.", file=sys.stderr)
        return 2
    env = dict(os.environ, **dict.fromkeys(HOST_FLAGS, "0"),
               PYTHONPATH=os.pathsep.join((str(ROOT / "src"), str(ROOT / "tests"))),
               GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="file")
    for name in groups:
        print(f"Running {name} offline checks.", flush=True)
        result = subprocess.run([sys.executable, "-m", "unittest", *GROUPS[name].split()],
                                cwd=ROOT / "tests", env=env, check=False)
        if result.returncode:
            print(f"Failed: {name}. Remaining groups were not run.", file=sys.stderr)
            return result.returncode
    if "evaluation" in groups:
        output = args.output or Path(tempfile.mkdtemp(prefix="tugboat-host-parity-"))
        output.mkdir(parents=True, exist_ok=True)
        commands = [([sys.executable, "tests/context_eval.py"], "context-evaluation.json"),
                    ([sys.executable, "tests/prompt_eval.py", "--workers"], "prompt-evaluation.json")]
        if args.baseline:
            commands[-1][0].extend(["--previous", str(args.baseline.resolve())])
        for command, filename in commands:
            with (output / filename).open("w", encoding="utf-8") as stream:
                result = subprocess.run(command, cwd=ROOT, env=env, stdout=stream, check=False)
            if result.returncode:
                print(f"Failed: {filename}. Reports: {output}", file=sys.stderr)
                return result.returncode
        print(f"Evaluation reports: {output}")
    print("Selected offline checks passed. Installed host behavior remains untested.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
