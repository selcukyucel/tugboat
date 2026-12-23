"""Run the four release scenarios for layered configuration in disposable repositories."""

import unittest

import test_configexplain
import test_layerinit
import test_layersync


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([
        test_layerinit.InitTests("test_incremental_adoption_and_governed_detach"),
        test_layersync.LayerSync("test_apps_share_reviewer_and_only_see_their_own_team_context"),
        test_configexplain.EvidenceTests("test_rejected_override"),
        test_configexplain.EvidenceTests("test_restore_committed_lock_then_require_new_policy"),
        test_layerinit.ExistingTeamTests("test_actual_legacy_host_files_survive_round_trip"),
    ])


if __name__ == "__main__":
    unittest.main(verbosity=2)
