# Security policy

## Report a vulnerability

Please **don't open a public issue** for a security problem. Use
[Report a vulnerability](https://github.com/sraghuvaran/eltmo/security/advisories/new) on GitHub, which only the
maintainers can read.

Say what an attacker could do, how to repeat it, and which version you run (Admin > Versions and upgrades, or
`backend/app/version.py`). Leave real passwords, tokens and customer data out of the report.

Eltmo is maintained by a small team, so there is no guaranteed response time. We will answer as soon as we can, work on
a fix with you in private, and name you in the release notes if you want.

## Supported versions

Fixes go into the latest release. There are no fixes for older versions, so upgrade first
([how](docs/install.md#13-upgrading-and-rolling-back)).

## What to expect from Eltmo

- **A developer can run code on the server.** dbt projects, macros and dlt pipelines are code. Give the developer role
  only to people you would give a shell on that machine, or keep Production on its own runners
  ([environment isolation](docs/environment-isolation.md)). A developer who runs code in their own workspace is not a
  vulnerability; one who reaches Production's credentials on an install with isolated runners is.
- **Without sign-in, everyone who can reach the port is an admin.** That is the default when you start Eltmo by hand on
  your own machine. The Docker image turns sign-in on.
- **Masking is a guard for people reading data, not a replacement for warehouse permissions**
  ([governance](docs/governance.md)).

What was reviewed, fixed and is still open: [docs/security-review.md](docs/security-review.md).
