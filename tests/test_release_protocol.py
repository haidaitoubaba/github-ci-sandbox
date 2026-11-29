import io
import json
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from scripts import release_protocol as protocol


SHA = "1" * 40
PIN = "2" * 40
RC = "v1.2.3-rc1"
FINAL = "v1.2.3"
REPO = "example/github-ci-sandbox"
APPROVER = "test-owner"


class FakeGitHub(protocol.GitHub):
    def __init__(self):
        self.repo = REPO
        self.release = None
        self.assets = {}
        self.writes = []
        self.fail_asset = None
        self.responses = {}

    def current(self, sha):
        if sha != SHA:
            raise protocol.ReleaseError("Main advanced")

    def request(self, path, *, method="GET", payload=None, upload=None, **kwargs):
        if method != "GET":
            self.writes.append((method, path))
        if path == "/releases?per_page=100":
            return [] if self.release is None else [self.release.copy()]
        if path == "/releases":
            self.release = dict(payload, id=11)
            return self.release.copy()
        if path == "/releases/11/assets?per_page=100":
            return list(self.assets.values())
        if path.startswith("/releases/11/assets?name="):
            name = path.split("=", 1)[1]
            if self.fail_asset == name:
                raise protocol.ReleaseError("Simulated interrupted upload")
            self.assets[name] = {
                "name": name, "state": "uploaded", "size": len(upload),
                "digest": f"sha256:{protocol.digest(upload)}",
            }
            return self.assets[name]
        if path == "/releases/11":
            self.release.update(payload, immutable=True, html_url="https://github.com/example/release")
            return self.release.copy()
        return self.responses[path]


class ReleaseTests(unittest.TestCase):
    def candidate_archive(self, files, entries=None):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, data in (files if entries is None else entries).items():
                archive.writestr(name, data)
            archive.writestr("manifest.json", protocol.encode({"files": protocol.describe(files)}))
            archive.writestr("SHA256SUMS.txt", protocol.checksums(files))
        return buffer.getvalue()

    def test_candidate_bundle_inventory_checksums_and_path_safety(self):
        files = {name: b"content" for name in protocol.inventory(RC)}
        artifact = self.candidate_archive(files)
        self.assertEqual(protocol.unpack_candidate(artifact, RC)[0], files)
        with self.assertRaisesRegex(protocol.ReleaseError, "inventory"):
            protocol.unpack_candidate(self.candidate_archive(files, {**files, "../other": b"x"}), RC)
        tampered = {name: b"modified" for name in files}
        with self.assertRaisesRegex(protocol.ReleaseError, "hash mismatch"):
            protocol.unpack_candidate(self.candidate_archive(files, tampered), RC)
        symlink = zipfile.ZipInfo(sorted(files)[0])
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        other = sorted(files)[1]
        with self.assertRaisesRegex(protocol.ReleaseError, "Unsafe"):
            protocol.unpack_candidate(self.candidate_archive(files, {symlink: b"link", other: b"x"}), RC)

    def test_exact_successful_workflow_run_and_stale_attempt_rejection(self):
        api = FakeGitHub()
        path = "/actions/runs/42"
        expected = {
            "id": 42, "run_attempt": 1, "head_sha": SHA, "head_branch": "main",
            "path": ".github/workflows/ci.yml", "event": "push", "status": "completed",
            "conclusion": "success", "head_repository": {"full_name": REPO},
        }
        api.responses[path] = {"run_attempt": 1}
        api.responses[path + "/attempts/1"] = expected.copy()
        api.responses[path + "/attempts/1/jobs?per_page=100"] = {
            "total_count": len(protocol.CI_JOBS),
            "jobs": [{"name": name, "conclusion": "success"} for name in protocol.CI_JOBS],
        }
        api.quality(42, 1, SHA)
        for change in ({"event": "pull_request"}, {"head_sha": PIN}, {"conclusion": "failure"}):
            with self.subTest(change=change):
                api.responses[path + "/attempts/1"] = {**expected, **change}
                with self.assertRaises(protocol.ReleaseError):
                    api.quality(42, 1, SHA)
        api.responses[path] = {"run_attempt": 2}
        with self.assertRaisesRegex(protocol.ReleaseError, "superseded"):
            api.quality(42, 1, SHA)

    def test_approval_requires_exact_comment_reviewer_and_environment(self):
        api = FakeGitHub()
        evidence_hash = "a" * 64
        api.run = Mock(return_value={"display_title": f"Review release evidence {evidence_hash}"})
        path = f"/environments/{protocol.ENVIRONMENT}"
        api.responses[path] = {
            "id": 3, "can_admins_bypass": False,
            "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True},
            "protection_rules": [{"type": "required_reviewers",
                                  "reviewers": [{"type": "User", "reviewer": {"login": APPROVER}}]}],
        }
        api.responses[path + "/deployment-branch-policies"] = {
            "branch_policies": [{"type": "branch", "name": "main"}]
        }
        reviews_path = "/actions/runs/42/approvals"
        good = {"state": "approved", "user": {"login": APPROVER},
                "comment": f"Approve {evidence_hash}", "environments": [{"id": 3}]}
        api.responses[reviews_path] = [good]
        api.approval(42, SHA, evidence_hash, APPROVER)
        for change in ({"comment": "Approved"}, {"state": "rejected"},
                       {"user": {"login": "automation"}}, {"environments": [{"id": 4}]}):
            with self.subTest(change=change):
                api.responses[reviews_path] = [{**good, **change}]
                with self.assertRaisesRegex(protocol.ReleaseError, "No matching"):
                    api.approval(42, SHA, evidence_hash, APPROVER)
        api.responses[path]["can_admins_bypass"] = True
        with self.assertRaisesRegex(protocol.ReleaseError, "admin bypass"):
            api.approval(42, SHA, evidence_hash, APPROVER)

    def test_expired_candidate_is_rejected_before_download(self):
        api = FakeGitHub()
        api.run = Mock()
        workflow = ".github/workflows/rc-candidate.yml"
        source = Path(workflow).read_text().replace(
            "haidaitoubaba/github-ci-templates", "example/github-ci-templates"
        )
        api.responses[f"/contents/{workflow}?ref={SHA}"] = {
            "content": protocol.base64.b64encode(source.encode()).decode(), "encoding": "base64"
        }
        pin = source.split("release-validation.yml@", 1)[1].splitlines()[0]
        api.responses["/actions/runs/42/artifacts?per_page=100"] = {"artifacts": [{
            "name": f"package-{RC}-42-1", "expired": True, "size_in_bytes": 100, "id": 77,
        }]}
        with self.assertRaisesRegex(protocol.ReleaseError, "expired"):
            api.candidate(RC, SHA, 42, 1, pin)

    def test_tag_collision_blocks_without_retargeting_existing_ref(self):
        api = FakeGitHub()
        api.responses[f"/git/ref/tags/{FINAL}"] = {"object": {"type": "tag", "sha": "3" * 40}}
        api.responses["/git/tags/" + "3" * 40] = {
            "tag": FINAL, "object": {"type": "commit", "sha": PIN}, "message": "External tag"
        }
        with self.assertRaisesRegex(protocol.ReleaseError, "Conflicting immutable tag"):
            api.tag(FINAL, SHA, "Managed release", create=True)
        self.assertEqual(api.writes, [])

    def test_interrupted_upload_resumes_verified_draft_and_publication_is_idempotent(self):
        api = FakeGitHub()
        assets = {"mac": b"macOS", "windows": b"Windows"}
        api.fail_asset = "windows"
        with self.assertRaisesRegex(protocol.ReleaseError, "interrupted"):
            api.publish(FINAL, SHA, "managed evidence", assets)
        self.assertTrue(api.release["draft"])
        self.assertEqual(set(api.assets), {"mac"})
        api.fail_asset = None
        url = api.publish(FINAL, SHA, "managed evidence", assets)
        self.assertEqual(url, api.release["html_url"])
        self.assertFalse(api.release["draft"])
        writes = api.writes.copy()
        self.assertEqual(api.publish(FINAL, SHA, "managed evidence", assets), url)
        self.assertEqual(api.writes, writes)
        with self.assertRaisesRegex(protocol.ReleaseError, "unmanaged"):
            api.publish(FINAL, SHA, "different approval", assets)
        api.assets["mac"]["digest"] = "sha256:" + "0" * 64
        with self.assertRaisesRegex(protocol.ReleaseError, "Conflicting asset"):
            api.publish(FINAL, SHA, "managed evidence", assets)
        self.assertEqual(api.writes, writes)

    def test_preview_validates_without_writes_and_tampered_finals_fail(self):
        api = Mock(repo=REPO)
        rc_files = {name: b"rc" for name in protocol.inventory(RC)}
        final_files = {name: b"final" for name in protocol.inventory(FINAL)}
        api.candidate.return_value = (11, "archive hash", rc_files)
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            (work / "final").mkdir()
            for name, blob in final_files.items():
                (work / "final" / name).write_bytes(blob)
            evidence = work / "release-evidence.json"
            evidence.write_bytes(protocol.encode({
                "schema": 1, "repository": REPO, "sha": SHA, "rc": RC, "final": FINAL,
                "quality_run": 33, "quality_attempt": 1, "rc_run": 34, "rc_attempt": 1,
                "template": PIN, "artifact": 11, "artifact_sha256": "archive hash",
                "rc_files": protocol.describe(rc_files), "final_files": protocol.describe(final_files),
            }))
            args = SimpleNamespace(evidence=evidence, reviewer=APPROVER, approval_run=42, publish=False)
            protocol.promote(api, args)
            api.approval.assert_called_once_with(42, SHA, protocol.digest(evidence.read_bytes()), APPROVER)
            api.publish.assert_not_called()
            self.assertFalse(api.tag.call_args.kwargs.get("create"))
            first = next(iter(final_files))
            (work / "final" / first).write_bytes(b"tampered")
            args.publish = True
            with self.assertRaisesRegex(protocol.ReleaseError, "hashes changed"):
                protocol.promote(api, args)
            api.publish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
