# Security policy

## Reporting a vulnerability

Please do **not** open a public issue for a security problem.

Report it privately instead:

1. Use the **Report a vulnerability** button on the repository's **Security**
   tab (GitHub private vulnerability reporting), if it is available.
2. Otherwise, contact the maintainer through the email address on their GitHub
   profile.

Include what you found, how to reproduce it, and which version or commit you
tested. You will get an acknowledgement as soon as the maintainer can send one,
and updates until the report is resolved. This is a personal project maintained
on a best-effort basis, so there is no guaranteed response time.

## Supported versions

Only the latest commit on the default branch is supported. This repository is a
template: a fix lands here, and projects created from it have to apply it
themselves.

## Scope

In scope: the application code, the Docker image definition, the scripts and the
CI examples in this repository.

Out of scope:

- Vulnerabilities in third-party dependencies. Report them upstream. Updates
  reach this repository through the dependency pins and Dependabot.
- Problems caused by how a deployment is configured. The defaults are described
  in the README under "Security notes", and [PRODUCTION.md](PRODUCTION.md) lists
  what the template deliberately does not provide (authentication, rate
  limiting, request-size limits, TLS).
