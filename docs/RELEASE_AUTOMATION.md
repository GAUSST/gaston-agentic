# Automatic signed releases

This is a repository-maintainer setup, not an installation or update step for Gaston users.

After successful native CLI validation of the current main commit, the publication workflow detects a new manifest version, signs its exact commit, checks GitHub's verified annotated tag and publishes the release. Pull-request runs, failed runs, stale main commits and already published versions do not publish. Existing tags are never replaced. Before a new tag is pushed, and again before its release is published, the workflow checks that the signing key is one the latest published release trusts.

## Release numbering

Maintainer decision: the next publication after v1.9.11 must be v2.1.2. Each component of every newly published version is an integer from 0 through 10 inclusive. Later releases must increase numerically and remain within this range. The numbering cap is a publication policy, not an updater compatibility restriction: previously signed releases are unchanged. Do not invent a different rollover rule. Both signed publication paths enforce the policy before creating a release. Policy-only changes may retain the already-published identity without creating or replacing its tag.

## Configure once

In the official repository's Settings → Secrets and variables → Actions, configure:

- Repository secret `GASTON_RELEASE_SIGNING_KEY`: ASCII-armored private OpenPGP release-signing key (prefer a dedicated key, not your personal key).
- Repository secret `GASTON_RELEASE_SIGNING_PASSPHRASE`: key passphrase, if applicable.
- Repository variable `GASTON_RELEASE_SIGNING_FINGERPRINT`: full signing key fingerprint.
- Repository variable `GASTON_RELEASE_SIGNING_EMAIL`: GitHub-verified email associated with the signing key.

Register the corresponding public key with GitHub under the trusted maintainer/bot account. Protect main and the release workflow; restrict repository write access and signing-secret management. Never paste a private key into chat, commit it, or include it in a project. Installed clients only accept the keys listed in `TRUSTED_RELEASE_KEYS`: follow "Release keys" in `docs/UPDATES.md` before changing this key.

The existing signed-tag workflow remains available for manually signed releases. Automatic publication runs directly after native validation because pushes made using the GitHub Actions token do not recursively trigger tag workflows.

After the one-time setup, merge a versioned PR with successful checks. The main validation and publication workflows handle the release. If setup was completed after the merge, manually run the existing Gaston native CLI validation workflow on main once to trigger publication.

Users only run `dev update` from their project after the release is published. They never need the source checkout or signing credentials.

## When GitHub has no macOS machine

GitHub sometimes gives up on a macOS job after about 15 minutes in its queue without ever starting it. The validation run then fails although nothing was tested. `retry-unassigned-runners.yml` waits 10 minutes and runs those jobs again on the same commit, for at most 8 attempts in total. Jobs that already passed are kept.

A shortage is never counted as a pass. The run stays failed, and no release is published, until every macOS job has run and passed. A real failure in any job, even next to a shortage, stops the automatic retries. So do a newer commit on the branch and a person starting another attempt.

If all attempts run out, open the failed validation run and choose **Re-run failed jobs** when capacity returns. A successful attempt on the current main commit publishes the release as usual.

A newer commit on a branch or pull request cancels that branch's older validation run. Runs on main are never cancelled this way.

## Trying every release

Validation also runs a trial of the version before it is published (Linux). After a release is published, `published-release-trial.yml` repeats it on Linux, macOS and Windows with the release itself. `.github/release_trial/trial.py` does what a developer does: it installs the previous release, runs `dev update`, goes back and updates again, and it answers `dev init` in a real terminal as a new user. A stand-in for Claude Code then does small real work in several projects. Some of that work is deliberately faulty, and the trial fails when Gaston accepts it, refuses good work, or crashes on odd input. It calls no model and can neither publish nor merge.

To repeat a failed trial, use the seed from its log: `python .github/release_trial/trial.py --new <tag> --old <tag> --seed <seed>`. Add `--source <checkout>` instead of the tags to try a correction. Logs of every step are attached to the run.

These repository-only files are intentionally outside the install manifest: old clients enforce a fixed allowed-path list, and the publication workflow is not part of the installed runtime.
