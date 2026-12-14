# Security policy

## Report vulnerabilities privately

Use GitHub's private **[Report a vulnerability](https://github.com/zhouguuyuan/MachinePilot/security/advisories/new)** flow for path escapes, permission bypasses, credential exposure, execution-isolation failures, or other security issues. Do not post exploit details, real policies, or sensitive logs in public issues or pull requests first.

Include the version/commit, affected feature, smallest isolated reproduction, expected and actual behavior, and possible impact. Use dedicated temporary resources, never demonstrations that delete real user data or publish remotely. Remove tokens, keys, private repository names, personal paths, and authentication headers.

If private reporting is unavailable, open a public issue requesting a private contact channel without technical details. Do not disclose the vulnerability because the private channel is unavailable. The project offers no fixed response SLA or unagreed bug bounty.

## Supported scope

Maintenance focuses on the latest release; security backports to older versions are not guaranteed. The complete platform currently targets Linux. Installed dependencies, successful process exits, and passing protocol fixtures do not establish environmental isolation or third-party service acceptance.

## Security boundaries

- Web is for loopback access, with Host/Origin validation, CSRF checks, and per-resource authorization. Never expose it directly to the internet or substitute a reverse proxy for authentication.
- Principals able to modify resource configuration, program source, or user services are inside the trust boundary. The platform does not defend against an attacker already controlling the current account.
- Plugin/Runtime provenance is not proof of trust. Executable third-party extensions need explicit authorization and working isolation.
- If the system denies bwrap, repair a supported execution environment rather than disabling security or silently running on the host.
- AI output is a proposal to validate, never a grant of file, network, deletion, or publication permission. Generic content filtering is not comprehensive DLP.
- Cancellation does not undo submitted systemd or remote-publication actions. Unknown outcomes must never replay automatically.
