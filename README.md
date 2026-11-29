# GitHub CI sandbox — Revision 4 pilot

This public repository contains synthetic fixtures only. It validates the independent GitHub CI/CD stack, pinned to the exact candidate template commit. No production repositories or GitLab services are used.

CI runs on PRs and main. RC simulation is read-only, validates the exact successful main CI run and builds two portable bundles. Artifact upload is disabled until free storage and billing safety are verified. No tags, real releases or privileged writer are created.

Template candidate: 10bc5083188f610c8c99753a7e5c84a68457487a

## Release protocol pilot

See [the release runbook](RELEASE-RUNBOOK.md) for the exact main, candidate
artifact and human approval evidence required by the sandbox release adapter.
