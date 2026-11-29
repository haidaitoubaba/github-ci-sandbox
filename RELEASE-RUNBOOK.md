# Sandbox release runbook

This pilot uses the synthetic demo fixture. Its Linux build generates a portable macOS
`.tar.gz` and Windows `.zip`. Desktop compatibility still requires human testing.

## Required repository settings

- Protect `main` with a required PR, checks from GitHub Actions, strict base freshness,
  no bypass, no force push and no deletion. For a solo maintainer use zero required PR
  approvals. Human approval applies separately to release promotion.
- Configure a `release-approval` environment with one designated human reviewer,
  selected branches limited to the branch `main`, and admin bypass disabled. Use
  prevent self-review when a separate authorized dispatch identity is available.
  Validate that the actual automation credential cannot record a human review.
- Protect the candidate and final tag patterns against updates and deletion. Apply
  a creation restriction suitable for the actual human publisher and test credential
  separation before enabling publication. Enable GitHub immutable releases.
- Keep the release writer credential on the user's workstation, with access to this
  sandbox only. Give CI tokens only read access. The operator needs Actions read,
  Administration read for the immutable-release setting and Contents write for
  the authorized tag/release write. A read-only credential is sufficient for rehearsals
  that read public repository and artifact data, subject to endpoint permissions.
- Leave `FREE_ARTIFACT_STORAGE_VERIFIED` unset until actual owner billing, no-overage
  protection and capacity are verified. Standard public Ubuntu compute is free.
  The upload lane uses seven-day retention. Clear the variable if eligibility
  changes. The read-only RC simulation can run with uploads disabled.

## Rehearsal

1. After a real main push run passes, dispatch **RC simulation** from `main` with its
   run ID and attempt. Check the exact source commit and manifest in the logs. For a
   rejection test, give the ID of a PR run and verify that packaging is blocked.
   Once repository-owner storage capacity and the zero-spend stop are verified,
   enable the variable, select the optional upload and check the downloaded blob
   against its GitHub API digest, then validate the enclosed manifest and checksums.
   This rehearsal does not require creating any tags or releases.
2. With the environment configured, use a synthetic 64-digit evidence hash to
   dispatch **Review release evidence**. Observe the pending gate, have the real
   designated reviewer enter the matching approval comment, and verify the run.
   This workflow has read-only permissions. A rejected run should never reach the
   review job's final step. Keep failed, pending and accepted run URLs.
3. Use a fresh test version, an authorized publisher, and the artifact-capacity
   gate to rehearse candidate evidence. The simulation workflow alone does not
   generate promotion eligibility. A simulation archive can test transport only.

## Candidate and promotion

Use the reviewed, clean sandbox main checkout and Python 3.11 or newer. In the
examples below, substitute the repository, version, trusted main/RC run IDs and
attempts, reviewed reusable workflow revision, and a fresh path outside the checkout.
The `GH_TOKEN` used by the operator must stay on a human-controlled device.

1. With authorization, use `python scripts/release_protocol.py --repo OWNER/REPO
   candidate-tag --rc VERSION-rcN --sha MAIN_SHA --quality-run RUN_ID
   --quality-attempt ATTEMPT --create`. An existing matching tag can be verified
   by omitting `--create`. Conflicting tags are an error.
2. Dispatch **RC candidate packages** with the tag and main CI coordinates. Have the
   tester download and exercise the portable files on the relevant systems.
3. Use `python scripts/release_protocol.py --repo OWNER/REPO prepare --rc VERSION-rcN
   --quality-run MAIN_RUN --quality-attempt MAIN_ATTEMPT --rc-run RC_RUN
   --rc-attempt RC_ATTEMPT --template TEMPLATE_SHA --output STAGING_PATH`.
   Review `release-evidence.json`, the RC archive checksums and the final-labeled
   bundle hashes. Confirm release notes and the target version before approval.
4. Dispatch **Review release evidence** from `main` using the printed SHA-256.
   The designated human reviewer enters `Approve HASH` verbatim after reviewing
   the candidate and exact packet. Use a fresh review run if evidence changes.
5. Use `python scripts/release_protocol.py --repo OWNER/REPO promote --evidence
   STAGING_PATH/release-evidence.json --approval-run RUN_ID --reviewer REVIEWER`.
   This previews the exact current main, CI and RC provenance, staged final bundles
   and native approval with zero writes. Only the authorized human publisher may
   repeat with `--publish` after explicit release authorization. Do not use it for
   the setup rehearsal. Serialize publication on the one operator workstation.

The publisher creates or verifies a matching annotated final tag, creates or
resumes only its matching draft, verifies all remote asset digests, and publishes
only after a final main recheck. If upload is interrupted, rerun with the same
approved evidence while it is current. An unexpected asset or an incomplete remote
asset record stops publication. If the main commit or artifact attempt changes, or
the RC artifact expires, prepare and approve a new candidate. The draft remains
available for an authorized maintainer to investigate. This release writer is
specific to the sandbox archive format. Other projects need their own reviewed
inventory, build, release-note and credential policies.
