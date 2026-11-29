"""Prepare and publish a reviewed sandbox release from a human-controlled workstation."""

import argparse
import base64
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

MAX_BYTES = 8 * 1024 * 1024
RC_PATTERN = r"(v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))-rc[1-9][0-9]*"
ENVIRONMENT = "release-approval"
CI_JOBS = {
    "quality / Python quality",
    "quality / Required quality gate",
    "portable-package-test / package",
}


class ReleaseError(ValueError):
    """Release evidence or repository state failed validation."""


def require(condition, message):
    if not condition:
        raise ReleaseError(message)


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def encode(value):
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def tagged_version(rc):
    match = re.fullmatch(RC_PATTERN, rc)
    require(match, "Invalid candidate version")
    return match[1]


def inventory(label):
    return {f"demo-{label}-mac.tar.gz", f"demo-{label}-windows.zip"}


def read_file(path):
    require(path.is_file() and not path.is_symlink(), f"Invalid file: {path.name}")
    require(0 < path.stat().st_size <= MAX_BYTES, f"Invalid file size: {path.name}")
    return path.read_bytes()


def describe(files):
    return [
        {"name": name, "size": len(blob), "sha256": digest(blob)}
        for name, blob in sorted(files.items())
    ]


def checksums(files):
    return "".join(f"{entry['sha256']}  {entry['name']}\n" for entry in describe(files)).encode()


class PublicDownloadRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, url):
        require(urllib.parse.urlsplit(url).scheme == "https", "Insecure artifact redirect")
        # The subsequent request uses GitHub's signed URL without the API credential.
        return urllib.request.Request(url)


class GitHub:
    def __init__(self, repo, token):
        require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII), "Invalid repository")
        require(token, "Use a credential held on the operator's workstation")
        self.repo = repo
        self.token = token
        self.download = urllib.request.build_opener(PublicDownloadRedirect())

    def request(self, path, *, method="GET", payload=None, upload=None, missing=False, raw=False):
        host = "uploads.github.com" if upload is not None else "api.github.com"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        data = None
        if payload is not None:
            data = encode(payload)
            headers["Content-Type"] = "application/json"
        if upload is not None:
            data = upload
            headers["Content-Type"] = "application/octet-stream"
        request = urllib.request.Request(
            f"https://{host}/repos/{self.repo}{path}", headers=headers, data=data, method=method
        )
        try:
            with self.download.open(request, timeout=30) as response:
                body = response.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as error:
            if error.code == 404 and missing:
                return None
            # Error bodies and signed URL redirects can contain sensitive request data.
            raise ReleaseError(f"GitHub returned HTTP {error.code} for {method} {path}") from None
        require(len(body) <= MAX_BYTES, "GitHub response exceeds the size limit")
        return body if raw else json.loads(body)

    def current(self, sha):
        require(re.fullmatch(r"[a-f0-9]{40}", sha), "Bad commit SHA")
        require(self.request("")["default_branch"] == "main", "Expected main as default branch")
        branch = self.request("/branches/main")
        require(branch["protected"], "Main branch has no server-side protection")
        require(branch["commit"]["sha"] == sha, "Main advanced. Prepare a fresh candidate")

    def run(self, run_id, attempt, sha, workflow, event):
        require(type(run_id) is int and run_id > 0, "Invalid run ID")
        require(type(attempt) is int and attempt > 0, "Invalid run attempt")
        latest = self.request(f"/actions/runs/{run_id}")
        require(latest["run_attempt"] == attempt, "Requested workflow run attempt was superseded")
        run = self.request(f"/actions/runs/{run_id}/attempts/{attempt}")
        expected = {
            "id": run_id, "run_attempt": attempt, "head_sha": sha, "head_branch": "main",
            "path": workflow, "event": event, "status": "completed", "conclusion": "success",
        }
        require(all(run.get(key) == value for key, value in expected.items()),
                "Expected successful workflow identity, commit, event and attempt")
        require(run["head_repository"]["full_name"] == self.repo, "Wrong workflow repository")
        return run

    def quality(self, run_id, attempt, sha):
        self.run(run_id, attempt, sha, ".github/workflows/ci.yml", "push")
        jobs = self.request(f"/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
        require(jobs["total_count"] == len(CI_JOBS) and
                {job["name"] for job in jobs["jobs"] if job["conclusion"] == "success"} == CI_JOBS,
                "Main CI did not pass every required job")

    def tag(self, name, sha, message, create=False):
        ref = f"/git/ref/tags/{urllib.parse.quote(name, safe='')}"
        tag = self.request(ref, missing=True)
        if tag is None and create:
            self.current(sha)
            annotated = self.request("/git/tags", method="POST", payload={
                "tag": name, "message": message, "object": sha, "type": "commit",
            })
            self.request("/git/refs", method="POST", payload={
                "ref": f"refs/tags/{name}", "sha": annotated["sha"],
            })
            tag = self.request(ref)
        require(tag and tag["object"]["type"] == "tag", f"Missing or lightweight tag: {name}")
        target = self.request(f"/git/tags/{tag['object']['sha']}")
        require(target["tag"] == name and target["object"]["sha"] == sha and
                target["object"]["type"] == "commit" and
                target["message"].rstrip("\n") == message, f"Conflicting immutable tag: {name}")

    def candidate(self, rc, sha, run_id, attempt, template):
        workflow = ".github/workflows/rc-candidate.yml"
        self.run(run_id, attempt, sha, workflow, "workflow_dispatch")
        source = self.request(f"/contents/{workflow}?ref={sha}")
        require(source.get("encoding") == "base64", "Unexpected candidate workflow content")
        pins = re.findall(
            r"(?m)^\s*uses: ([^\s@]+/\.github/workflows/[^\s@]+)@([a-f0-9]{40})$",
            base64.b64decode(source["content"]).decode(),
        )
        template_repo = self.repo.split("/")[0] + "/github-ci-templates/.github/workflows/"
        require(len(pins) == 2 and dict(pins) == {
            template_repo + "release-validation.yml": template,
            template_repo + "portable-package.yml": template,
        }, "Candidate template source or pin changed")
        matches = self.request(f"/actions/runs/{run_id}/artifacts?per_page=100")
        name = f"package-{rc}-{run_id}-{attempt}"
        matches = [item for item in matches["artifacts"] if item["name"] == name]
        require(len(matches) == 1, "Candidate artifact missing or ambiguous")
        artifact = matches[0]
        require(not artifact["expired"] and 0 < artifact["size_in_bytes"] <= MAX_BYTES,
                "Candidate artifact expired or exceeds the size limit")
        archive = self.request(f"/actions/artifacts/{artifact['id']}/zip", raw=True)
        require(artifact.get("digest") == f"sha256:{digest(archive)}", "Provider artifact digest mismatch")
        files, manifest = unpack_candidate(archive, rc)
        expected = {
            "label": rc, "repository": self.repo, "sha": sha, "workflow_sha": sha,
            "ref": "refs/heads/main", "run_id": str(run_id), "run_attempt": str(attempt),
            "workflow_ref": f"{self.repo}/{workflow}@refs/heads/main",
        }
        require(all(manifest.get(key) == value for key, value in expected.items()),
                "Candidate manifest identity mismatch")
        return artifact["id"], digest(archive), files

    def approval(self, run_id, sha, packet_sha, reviewer):
        workflow = ".github/workflows/release-approval.yml"
        run = self.run(run_id, 1, sha, workflow, "workflow_dispatch")
        require(run["display_title"] == f"Review release evidence {packet_sha}",
                "Approval run covers different evidence")
        env = self.request(f"/environments/{ENVIRONMENT}")
        require(env["deployment_branch_policy"] == {
            "protected_branches": False, "custom_branch_policies": True,
        }, "Approval environment must use selected branches")
        policies = self.request(f"/environments/{ENVIRONMENT}/deployment-branch-policies")
        require([(rule["type"], rule["name"]) for rule in policies["branch_policies"]] ==
                [("branch", "main")], "Approval environment is not limited to main")
        rule = [rule for rule in env["protection_rules"] if rule["type"] == "required_reviewers"]
        require(len(rule) == 1 and [(entry["type"], entry["reviewer"]["login"].lower())
                for entry in rule[0]["reviewers"]] == [("User", reviewer.lower())],
                "Expected a single designated human reviewer")
        require(env.get("can_admins_bypass") is False, "Approval environment allows admin bypass")
        reviews = self.request(f"/actions/runs/{run_id}/approvals")
        reviews = [review for review in reviews if any(
            item["id"] == env["id"] for item in review["environments"]
        )]
        require(len(reviews) == 1 and reviews[0]["state"].lower() == "approved" and
                reviews[0]["user"]["login"].lower() == reviewer.lower() and
                reviews[0]["comment"].strip() == f"Approve {packet_sha}",
                "No matching human approval comment, identity and environment")

    def publish(self, label, sha, body, assets):
        self.current(sha)
        matches = self.request("/releases?per_page=100")
        require(len(matches) < 100, "Release list requires manual reconciliation before publishing")
        matches = [item for item in matches if item["tag_name"] == label]
        require(len(matches) <= 1, "Ambiguous release state")
        if matches:
            release = matches[0]
        else:
            release = self.request("/releases", method="POST", payload={
                "tag_name": label, "target_commitish": sha, "name": label,
                "body": body, "draft": True, "prerelease": False,
            })
        require(release["body"] == body and release["tag_name"] == label and
                not release["prerelease"], "Conflicting unmanaged release")
        release_id = release["id"]
        expected = {entry["name"]: entry for entry in describe(assets)}

        def verify(partial):
            records = self.request(f"/releases/{release_id}/assets?per_page=100")
            names = {record["name"] for record in records}
            require(len(names) == len(records) and names <= expected.keys(), "Unexpected release assets")
            require(partial or names == expected.keys(), "Release asset inventory incomplete")
            for record in records:
                entry = expected[record["name"]]
                require(record["state"] == "uploaded" and record["size"] == entry["size"] and
                        record["digest"] == "sha256:" + entry["sha256"],
                        f"Conflicting asset: {entry['name']}")
            return names

        seen = verify(release["draft"])
        if release["draft"]:
            for name in sorted(expected.keys() - seen):
                self.request(f"/releases/{release_id}/assets?name={urllib.parse.quote(name)}",
                             method="POST", upload=assets[name])
            verify(False)
            self.current(sha)
            release = self.request(f"/releases/{release_id}", method="PATCH", payload={"draft": False})
        require(not release["draft"] and release.get("immutable") is True,
                "Published release immutability was not confirmed")
        verify(False)
        return release["html_url"]


def unpack_candidate(archive, rc):
    wanted = inventory(rc)
    expected = wanted | {"manifest.json", "SHA256SUMS.txt"}
    with zipfile.ZipFile(io.BytesIO(archive)) as container:
        entries = container.infolist()
        require(len(entries) == len(expected) and {entry.filename for entry in entries} == expected,
                "Unexpected candidate ZIP inventory")
        require(all(0 < entry.file_size <= MAX_BYTES and
                    not stat.S_ISLNK(entry.external_attr >> 16) for entry in entries) and
                sum(entry.file_size for entry in entries) <= MAX_BYTES,
                "Unsafe candidate ZIP metadata")
        files = {name: container.read(name) for name in wanted}
        manifest = json.loads(container.read("manifest.json"))
        require(sorted(manifest.get("files", []), key=lambda entry: entry["name"]) == describe(files)
                and container.read("SHA256SUMS.txt") == checksums(files), "Candidate bundle hash mismatch")
    return files, manifest


def rc_message(repo, rc, sha, quality_run, quality_attempt):
    return f"Managed RC {rc}\n{repo}@{sha}\nMain CI: {quality_run}/{quality_attempt}"


def verify_bundles(root, work, files, label, sha):
    work.mkdir()
    for name, blob in files.items():
        (work / name).write_bytes(blob)
    subprocess.run([sys.executable, str(root / "scripts/ci_verify.py"), "--label", label,
                    "--commit", sha, "--directory", str(work)], check=True)


def load_evidence(path):
    raw = read_file(path)
    value = json.loads(raw)
    require(raw == encode(value) and value["schema"] == 1, "Evidence file is noncanonical")
    require(tagged_version(value["rc"]) == value["final"], "Evidence targets a different version")
    require(re.fullmatch(r"[a-f0-9]{40}", value["template"]), "Invalid template pin")
    return raw, value


def verify_candidate(api, evidence):
    sha, rc = evidence["sha"], evidence["rc"]
    api.current(sha)
    api.quality(evidence["quality_run"], evidence["quality_attempt"], sha)
    api.tag(rc, sha, rc_message(api.repo, rc, sha, evidence["quality_run"], evidence["quality_attempt"]))
    return api.candidate(rc, sha, evidence["rc_run"], evidence["rc_attempt"], evidence["template"])


def prepare(api, args):
    label = tagged_version(args.rc)
    root = Path(__file__).resolve().parents[1]
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    require(not subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=all"], cwd=root, text=True
    ).strip(), "Use a clean checkout to build final bundles")
    require(re.fullmatch(r"[a-f0-9]{40}", args.template), "Invalid template pin")
    evidence = {
        "schema": 1, "repository": api.repo, "sha": sha, "rc": args.rc, "final": label,
        "quality_run": args.quality_run, "quality_attempt": args.quality_attempt,
        "rc_run": args.rc_run, "rc_attempt": args.rc_attempt, "template": args.template,
    }
    artifact, artifact_sha, files = verify_candidate(api, evidence)
    work = args.output.resolve()
    require(not work.is_relative_to(root), "Put staging output outside the reviewed checkout")
    work.mkdir()
    verify_bundles(root, work / "rc", files, args.rc, sha)
    dist = work / "final"
    subprocess.run([sys.executable, str(root / "scripts/ci_package.py"), "--label", label,
                    "--commit", sha, "--output-dir", str(dist)], check=True)
    subprocess.run([sys.executable, str(root / "scripts/ci_verify.py"), "--label", label,
                    "--commit", sha, "--directory", str(dist)], check=True)
    final_files = {name: read_file(dist / name) for name in inventory(label)}
    evidence.update(artifact=artifact, artifact_sha256=artifact_sha, rc_files=describe(files),
                    final_files=describe(final_files))
    raw = encode(evidence)
    (work / "release-evidence.json").write_bytes(raw)
    print(f"Review the RC and final package evidence. GitHub approval comment: Approve {digest(raw)}")


def promote(api, args):
    raw, evidence = load_evidence(args.evidence)
    require(evidence["repository"] == api.repo, "Wrong release repository")
    sha, label = evidence["sha"], evidence["final"]
    artifact, artifact_sha, rc_files = verify_candidate(api, evidence)
    require(artifact == evidence["artifact"] and artifact_sha == evidence["artifact_sha256"] and
            describe(rc_files) == evidence["rc_files"], "Candidate evidence changed")
    dist = args.evidence.parent / "final"
    require({file.name for file in dist.iterdir()} == inventory(label), "Unexpected final files")
    files = {name: read_file(dist / name) for name in inventory(label)}
    require(describe(files) == evidence["final_files"], "Final package hashes changed")
    packet_sha = digest(raw)
    api.approval(args.approval_run, sha, packet_sha, args.reviewer)
    if not args.publish:
        print("Exact RC, final assets and human approval verified. Preview complete.")
        return
    api.current(sha)
    require(api.request("/immutable-releases").get("enabled") is True,
            "Enable immutable releases before publication")
    message = f"Managed release {label}\nEvidence: {packet_sha}\nApproval run: {args.approval_run}"
    api.tag(label, sha, message, create=True)
    body = (f"{message}\n\nCandidate: {evidence['rc']} at {sha}\n"
            f"RC run: {evidence['rc_run']}/{evidence['rc_attempt']}\n")
    files.update({"release-evidence.json": raw, "SHA256SUMS.txt": checksums(files)})
    print(api.publish(label, sha, body, files))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    candidate = commands.add_parser("candidate-tag")
    candidate.add_argument("--sha", required=True)
    candidate.add_argument("--create", action="store_true")
    prep = commands.add_parser("prepare")
    for command in (candidate, prep):
        command.add_argument("--rc", required=True)
        command.add_argument("--quality-run", type=int, required=True)
        command.add_argument("--quality-attempt", type=int, required=True)
    prep.add_argument("--rc-run", type=int, required=True)
    prep.add_argument("--rc-attempt", type=int, required=True)
    prep.add_argument("--template", required=True)
    prep.add_argument("--output", type=Path, required=True)
    promotion = commands.add_parser("promote")
    promotion.add_argument("--evidence", type=Path, required=True)
    promotion.add_argument("--approval-run", type=int, required=True)
    promotion.add_argument("--reviewer", required=True)
    promotion.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    try:
        api = GitHub(args.repo, os.environ.get("GH_TOKEN"))
        if args.command == "candidate-tag":
            final = tagged_version(args.rc)
            api.current(args.sha)
            api.quality(args.quality_run, args.quality_attempt, args.sha)
            require(api.request(f"/git/ref/tags/{final}", missing=True) is None,
                    "A final tag already exists")
            api.tag(args.rc, args.sha,
                    rc_message(api.repo, args.rc, args.sha, args.quality_run, args.quality_attempt),
                    create=args.create)
        elif args.command == "prepare":
            prepare(api, args)
        else:
            promote(api, args)
    except (OSError, KeyError, TypeError, ValueError, zipfile.BadZipFile,
            subprocess.CalledProcessError) as error:
        parser.exit(1, f"Release stopped: {error}\n")


if __name__ == "__main__":
    main()
