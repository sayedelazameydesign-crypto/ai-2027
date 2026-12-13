"""Hermetic fake-gh tests: inventory correctness is not live account security proof."""
from __future__ import annotations

import json
import subprocess
import unittest
from unittest.mock import patch

from scripts import github_free_audit as audit


def repo(*, empty: bool = False, private: bool = False) -> dict:
    """Return public fixture metadata without account credentials."""
    return {"nameWithOwner": "example/demo", "isEmpty": empty, "isPrivate": private,
            "isArchived": False, "isFork": False, "viewerPermission": "ADMIN",
            "defaultBranchRef": {"name": "" if empty else "main"}, "licenseInfo": None}


class FreeAuditTests(unittest.TestCase):
    """Prove negative/unknown observations stay distinct and all API calls are GET."""

    def test_get_uses_explicit_get(self) -> None:
        with patch.object(audit, "run_gh", return_value={}) as run:
            audit.get("user")
        run.assert_called_once_with(["api", "--method", "GET", "user"])

    def test_denied_never_means_disabled_and_error_is_sanitized(self) -> None:
        result = subprocess.CompletedProcess([], 1, "sensitive response", "HTTP 403 secret")
        with patch.object(audit.subprocess, "run", return_value=result):
            observed = audit.run_gh(["api", "user"])
        self.assertEqual(observed["state"], "unknown")
        self.assertEqual(observed["http_status"], 403)
        self.assertNotIn("secret", json.dumps(observed))
        self.assertNotIn("sensitive", json.dumps(observed))

    def test_timeout_stays_unknown(self) -> None:
        with patch.object(audit.subprocess, "run", side_effect=subprocess.TimeoutExpired([], 40)):
            self.assertEqual(audit.get("user")["reason"], "timeout")

    def test_invalid_json_stays_unknown(self) -> None:
        result = subprocess.CompletedProcess([], 0, "not JSON", "")
        with patch.object(audit.subprocess, "run", return_value=result):
            self.assertEqual(audit.get("user")["reason"], "invalid_json")

    def test_names_filter_drops_file_content_and_arbitrary_paths(self) -> None:
        observed = audit.names_at({"state": "observed", "data": [
            {"name": "README.md", "content": "private", "download_url": "untrusted"},
            {"name": ".env", "content": "secret"},
        ]}, audit.MANIFESTS)
        self.assertEqual(observed["names"], ["README.md"])
        self.assertNotIn("private", json.dumps(observed))
        self.assertNotIn("secret", json.dumps(observed))

    def test_unknown_directory_does_not_become_missing_config(self) -> None:
        result = {"state": "unknown", "http_status": 404}
        self.assertEqual(audit.names_at(result, audit.GOVERNANCE), result)
        self.assertEqual(audit.names_at({"state": "observed", "data": {}},
                                       audit.GOVERNANCE)["state"], "unknown")

    def test_empty_still_queries_settings_not_files(self) -> None:
        with patch.object(audit, "get", return_value={"state": "unknown"}) as get:
            row = audit.audit_repo(repo(empty=True))
        self.assertEqual(get.call_count, 2)
        self.assertEqual(row["default_branch"]["state"], "not_applicable")
        self.assertEqual(row["rulesets"]["state"], "unknown")

    def test_metadata_truncation_and_observed_false_are_explicit(self) -> None:
        replies = [
            {"state": "observed", "data": []},
            {"state": "observed", "data": {"total_count": 101, "workflows": []}},
            {"state": "observed", "data": {"name": "main", "protected": False,
                                             "commit": {"sha": "a" * 40}}},
            {"state": "unknown", "http_status": 404},
            {"state": "observed", "data": []},
        ]
        with patch.object(audit, "get", side_effect=replies):
            row = audit.audit_repo(repo())
        summary = audit.summarize([row])
        self.assertEqual(summary["protected_default_branch_false"], 1)
        self.assertEqual(summary["workflow_lists_truncated"], 1)
        self.assertEqual(summary["repositories_with_active_ruleset"], 0)
        self.assertEqual(row["github_files"]["state"], "unknown")

    def test_private_snapshot_is_refused_before_probes(self) -> None:
        with patch.object(audit, "run_gh", return_value={"state": "observed", "data": [repo(private=True)]}):
            with patch.object(audit, "get") as get:
                with self.assertRaisesRegex(RuntimeError, "Private inventory"):
                    audit.collect("example")
                get.assert_not_called()

    def test_invalid_owner_or_repository_rejected(self) -> None:
        with self.assertRaises(ValueError):
            audit.collect("../bad")
        row = repo()
        row["nameWithOwner"] = "example/../../bad"
        with self.assertRaises(ValueError):
            audit.audit_repo(row)

    def test_failed_or_capped_listing_not_complete(self) -> None:
        with patch.object(audit, "run_gh", return_value={"state": "unknown"}):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                audit.collect("example")
        with patch.object(audit, "run_gh", return_value={"state": "observed", "data": [repo()] * 1000}):
            with self.assertRaisesRegex(RuntimeError, "bound reached"):
                audit.collect("example")

    def test_unexpected_settings_shapes_are_not_observations(self) -> None:
        with patch.object(audit, "get", side_effect=[
            {"state": "observed", "data": {"unexpected": "not retained"}},
            {"state": "observed", "data": ["not workflow metadata"]},
        ]):
            row = audit.audit_repo(repo(empty=True))
        self.assertEqual(row["rulesets"]["state"], "unknown")
        self.assertEqual(row["workflows"]["state"], "unknown")
        self.assertNotIn("not retained", json.dumps(row))

    def test_mismatched_owner_refuses_probes(self) -> None:
        with patch.object(audit, "run_gh", return_value={"state": "observed", "data": [repo()]}):
            with patch.object(audit, "get") as get:
                with self.assertRaisesRegex(RuntimeError, "Unexpected repository owner"):
                    audit.collect("someone-else")
                get.assert_not_called()

    def test_null_plan_2fa_remain_unknown(self) -> None:
        row = repo(empty=True)
        with patch.object(audit, "run_gh", return_value={"state": "observed", "data": [row]}):
            with patch.object(audit, "get", return_value={"state": "observed", "data": {}}):
                with patch.object(audit, "audit_repo", return_value={
                    "repository": row, "rulesets": {"state": "unknown"},
                    "workflows": {"state": "unknown"}, "default_branch": {"state": "not_applicable"},
                    "github_files": {"state": "not_applicable"},
                }):
                    report = audit.collect("example")
        self.assertIsNone(report["account"]["plan_name"])
        self.assertIsNone(report["account"]["two_factor_authentication"])
        self.assertEqual(report["summary"]["protected_default_branch_false"], 0)


if __name__ == "__main__":
    unittest.main()
