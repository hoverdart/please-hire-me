# Security

Report security problems through [GitHub private vulnerability reporting](https://github.com/hoverdart/please-hire-me/security/advisories/new). Include the affected version, a minimal reproduction with invented applicant data, and the expected and observed behavior.

Keep resumes, filled answers, tokens, cookies, passwords, screenshots and private logs out of public issues. If reproducing the issue could send an application, upload a document or create an account, use a local fixture instead.

The supported deployment is one applicant's private local installation. The dashboard binds to loopback and requires its access token. It is not an internet-facing multi-user service. Use the Pi desktop or an authenticated SSH tunnel to access another machine's loopback dashboard.

The current release candidate receives fixes. Older revisions may lack current transport safeguards, dependency patches and recovery behavior. Follow the upgrade and rollback procedure in the [release runbook](docs/final-release-runbook.md), preserving the latest application history.

If an incident may have exposed credentials, pause work, preserve the current ledger and evidence, revoke the affected credentials through their providers, and reconnect only after checking the installation. An uncertain employer request must stay held for verification. Removing a local error or reinstalling the app does not establish that the employer received nothing.

## Dependency review on December 31, 2026

ReportLab brings in Pillow 13.0.0. The [Pillow advisory](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) affects specific integer operations exposed through ImageMath. The application produces text PDFs and has no use for this interface. No patched Pillow release was available at review time.

CI reports this finding as a warning only while it is the sole finding, the release remains current and unpatched, and a scan of application and locked runtime wheel Python sources finds no references to the affected interface outside its definition. This is a source check. It cannot detect every dynamically constructed call. A new Pillow release, a listed fix, another advisory, a failed inspection or January 15, 2027 UTC ends the exception. Update both locks and remove the exception when a patched version is available. Run the unfiltered audit in CONTRIBUTING.md before a public package release.
