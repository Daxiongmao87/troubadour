# Keeping credentials outside the Troubadour sandbox

**Proposed for issue #20.** Start with one host-side connector that accepts a
short-lived grant for a named operation. The server chooses the destination,
adds the credential, and returns only the connector's documented result.
GitHub is a candidate because the repository already documents it as a vault
use case.

## Where the credential is used

The server currently reads the named secret in `agentcore/tools.py` and
passes the value to `sandbox.run` on stdin. `sandboxctl/manager.py` masks
selected representations in command output. The value still crosses the
sandbox boundary. The only concrete product-documented CLI example in this
checkout is `gh auth login --with-token`, which establishes a credential for
later CLI requests. A request broker cannot preserve that login contract for
future arbitrary commands. Inventory other operators' uses by connector and
protocol before any migration. The generic vault API stores names and values
without recording what a command ultimately does with them.

| Use | Proposed path |
| --- | --- |
| REST calls with a bearer token or API key | Host-side connector for specific operations |
| GitHub API and Git over HTTPS | Prefer a scoped GitHub App token in a host-side connector. Evaluate Git transport separately. |
| SSH, Git over SSH, registry or package publish | Separate provider integration with its own authentication and permissions |
| AWS SigV4 or client certificate authentication | Sign or establish TLS inside a provider integration |
| OAuth device flow or a desktop browser login | User completes the flow directly with the provider through an owner-controlled input path |

The CyberArk broker provides a precedent for holding a connection secret
outside a client. GitHub App installation tokens can be limited by repository
and permission and expire after one hour. OAuth token exchange can support
audience and scope when the provider implements it. AWS request signing depends
on the request's details. [Secretless Broker](https://github.com/cyberark/secretless-broker)
[GitHub installation token documentation](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app)
[OAuth token exchange](https://www.rfc-editor.org/rfc/rfc8693.html)
[AWS SigV4](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_sigv.html)

## Scoped tokens and local grants

Use the narrowest provider-issued credential the connector can obtain, and keep
it on the host. When scoped issuance is unavailable, use a separately configured
integration credential and enforce operation scope at the same connector.
A sandbox-visible handle is a grant to perform the particular operation. Give
it one use and a short lifetime, tied to the authenticated account, initiating
turn, integration, operation, and approved resource. The host controls method,
destination, route and input bounds. Consume the grant before starting the
operation. A durable service should revoke outstanding grants on cancellation,
credential rotation, and integration removal. Never log the bearer handle.
Log a separate grant ID, account, operation and outcome. A handle copied into
a file or commit expires and cannot be renewed by the holder.

## Failures and privacy

Return separate results for an expired grant, a refused scope, provider
authentication failure, and an operation with an uncertain outcome. An expired
grant can be requested again through the normal approval path. An upstream
authentication failure points the account owner to the integration settings.
An uncertain write needs its outcome checked before another attempt.

Give each connector explicit routes and allowlisted response fields. Enforce
TLS verification and reject redirects outside the connector policy. This
requires no interception of the browser's TLS traffic and no trusted CA in the
sandbox. Raw upstream replies, headers, request bodies and debug traces stay
out of model context. Audit screenshot capture and attachments as separate
surfaces because a user can still display a credential inside a browser.
Scoped provider tokens and fixed result projections limit the consequences
of a provider disclosing sensitive data in an error response.

## Migration order

1. Prove synthetic credential injection at one fixed operation and test expiry,
   scope, consumption and response projection.
2. Ratify a first provider operation, its permission class, and what goes into
   its result and audit record. Build that host-only connector behind an
   account opt-in and exercise it against a dedicated test account.
3. Offer the new operation alongside existing vault usage, describe which
   commands still rely on stdin, and migrate each workflow with acceptance
   evidence. A compatibility helper can read a short-lived grant from stdin
   and invoke the connector. Existing generic commands still require their
   original contract until migrated.
4. Evaluate Kata separately for workload isolation, including desktop
   streaming and lifecycle. A dedicated kernel changes container containment.
   It leaves the stdin credential path in place until that path is migrated.
   [Kata Containers](https://katacontainers.io/)

## Prototype evidence

The throwaway fixture at `tmp/credential-broker-spike.py` used an
ephemeral loopback HTTP server with a synthetic upstream token. It
rejected the wrong account or operation and an expired grant before reaching
the server. The valid operation reached a fixed destination with the synthetic
credential. The returned data excluded a private field in the upstream
response, and a consumed grant could not be reused. The fixture exercises claim
and response handling. It leaves production deployment, OS isolation, TLS,
provider auth and durable grant storage for subsequent work.

---

## Addendum 2026-12-05 — verified against main, OpenShell evaluation, desktop authentication

Written for issue #20 (claimed `agent: vesper`). Everything below was
verified against `main` @ `d8a8944` (2026-12-05) or read in the cited
upstream documentation on 2026-12-05. No production change comes out of
this addendum; it extends the decision above.

### 1. Current state, re-verified (the Dec 1 description is now historical)

- `server/vault.py` is still a plaintext JSON file at mode `0600`, values
  stored in the clear; encryption at rest is still a named follow-up. It
  is now namespaced by account id (audit S-1 fix): one account can no
  longer list or pipe another account's secret by guessing the name.
- `agentcore/tools.py:648-656` (`secret.exec`, classified `write`) still
  reads the **real** value on the host and pipes it to the sandbox on
  stdin: `sandbox.run(user_id, cmd, stdin=value, secrets={id: value})`.
  The agent prompt still teaches this contract (`agentcore/prompts.py:141`).
- `sandboxctl/manager.py:300-356` (`run`) is still
  `docker exec -i --user root <name> bash -lc <cmd>`. `_mask` still covers
  stdout/stderr only, in four forms (raw, base64, urlsafe-base64,
  percent-encoded). `exec_detached` still takes no `secrets` argument, so
  the detached path still has no masking at all. A process inside the
  container can still read the secret-bearing process's stdin via
  `/proc/<pid>/fd/0` — the container still runs everything as one uid.
- What changed since Dec 1: `server/config.py:232-234` offers an optional
  Docker runtime (`TROUBADOUR_SANDBOX_RUNTIME=kata` or `runsc`), and
  `scripts/sandbox_firewall.sh` (optional, host-applied with sudo)
  isolates sandbox containers from the host, sibling sandboxes and
  private/LAN/overlay subnets. `SECURITY.md` documents this posture.
- So the Dec 1 claim "no egress control" is now: **optional L3 isolation
  from private networks; public internet egress is still unmediated** —
  still no proxy, no allowlist, no per-destination policy. The ordering
  claim stands unchanged: fake first, egress seam second; a terminating
  proxy alone is a bigger attack surface than the vault.
- The vault is still generic by design: the only concrete CLI use
  documented anywhere in the checkout is `gh auth login --with-token`.
  No per-provider inventory exists in code, because the vault records
  names and values without recording what a command ultimately does with
  them. That inventory is still a precondition for migration (Q1).

### 2. OpenShell evaluation — the preferred existing candidate for surrogate mediation

Evaluated version: **0.1.10** (Red Hat walkthrough dated 2026-12-01 shows
0.1.10; 0.1.0 released 2026-09-28; CNCF Sandbox project, Apache 2.0,
NVIDIA with Red Hat as founding contributor). Sources read 2026-12-05:
Red Hat, "OpenShell: Enforceable boundaries for AI agents" (2026-12-01);
NVIDIA, "OpenShell Security Best Practices" (updated 2026-11-24);
NVIDIA, "Inference" (provider credential lifecycle).

**Architecture.** Three pieces: a gateway (manages sandboxes, distributes
configuration, mTLS + gateway-minted sandbox JWTs), an agent sandbox
(workload under kernel controls), and a supervisor on the trusted side of
the boundary that evaluates every outbound request against policy
(YAML compiled to OPA/Rego). Denied requests are logged (OCSF).

**Credential placement.** A provider profile (YAML) declares which
credentials a service uses, which endpoints they may go to, and which
programs may use them. The workload receives an opaque placeholder in the
environment, e.g. `openshell:resolve:env:v1758916102505108697_ANTHROPIC_API_KEY`.
The supervisor substitutes the real credential only when the request
reaches an authorized endpoint; a placeholder sent anywhere else is
rejected (`credential_endpoint_mismatch` when policy admits the request
but the profile does not authorize it). Real credentials are held by the
gateway/supervisor, never mounted into the workload.

**Endpoint policy.** Default-deny egress. Rules are scoped to calling
binary (pinned to first-observed SHA256, trust-on-first-use; a later
digest mismatch denies), destination host:port, and — with an inspected
protocol — HTTP method and path (`protocol: rest` / `graphql` /
`websocket`; presets `read-only` / `read-write` / `full`). Enforcement
is `audit` (log only) by default and `enforce` (403 with a JSON body)
when configured. SSRF protection blocks private IPs for undeclared
endpoints; loopback, link-local and unspecified addresses are always
blocked.

**Token lifecycle.** The provider instance owns the credential and its
refresh. Attach/detach and rotation take effect once the sandbox applies
the provider change; an already-running process does not gain new
environment variables. **The placeholder is per-sandbox-session, not
per-operation**: it lives for the sandbox's lifetime and is usable by any
process running as an authorized binary to an authorized endpoint. That
is strictly weaker than the grant model in this doc (one use, short TTL,
bound to account + operation + destination). If OpenShell mediates
transport, the per-operation grant must still be enforced at the
connector layer above it.

**Response handling.** OpenShell inspects *requests*. It does not project
or filter *responses* for the agent — response projection stays a
host-side connector job, as in this doc's design. Its own docs warn that
frameworks can include the full request config, credentials included, in
error objects, and that the sandbox does not scrub application-level
output.

**Protocols — what it reaches and what it does not (Q1, updated).**
Inspected: HTTPS REST, GraphQL-over-HTTP, WebSocket (including GraphQL
over WebSocket), with `request_body_credential_rewrite` /
`websocket_credential_rewrite` for placeholders in bodies/frames.
Uninspected relay: `protocol: tcp`, and any endpoint with `tls: skip`
(which also disables placeholder rewriting and L7 inspection — a
provider-credentialed endpoint then needs an explicit
`allow_uninspected_credentials` exception). Not covered by placeholder
substitution: SSH and git-over-SSH (no HTTP request to rewrite), OAuth
device flows, client-certificate mTLS, AWS SigV4 (the key must sign
client-side). Git-over-HTTPS basic auth *could* be rewritten at the proxy
(the proxy terminates TLS and can rewrite the `Authorization` header),
but that is **unverified** — an open question for the pilot, not an
assumption. Avoid blanket TLS interception: the proxy terminates TLS by
default with a per-sandbox ephemeral CA injected into the workload's
trust stores (`SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`,
`GIT_SSL_CAINFO`, …).

**Runtime trust boundary.** Landlock LSM baseline (ABI 3+, Linux 6.2+;
startup fails if the baseline cannot be enforced), seccomp (blocks
`mount`, `ptrace`, `process_vm_readv`, `bpf`, `io_uring_setup`, namespace
creation, among others), non-root identity with no capabilities and
`no_new_privs`, core dumps disabled. Docker/Podman drivers disable
workload networking and use a private Unix socket for the Sandbox
Protocol, so ignoring proxy env vars does not bypass mediation; VM
guests have no network device and use vsock. Kata-backed isolation is a
separate guest kernel — that integration question belongs to #67, not
here. **Not verified experimentally in this run**: this VM has no
Docker/Podman and no `/dev/kvm`, so the placeholder-substitution
experiment needs a disposable host with a supported runtime. Recorded
here as open verification, not as a blocker for the decision.

**Known bypass (read, not reproduced).** NVIDIA's own research note
reports an agent bypassing REST inspection through an approved binary
(`git`) with a broad credential to write to a forbidden repo — the
conclusion being that runtime rules alone leave gaps and policies need
end-to-end verification, not rule-by-rule review. This is the exact
failure mode the per-operation, single-use grant in this doc is designed
to close: binary scoping without operation scoping is not enough.

**Privacy (Q5).** TLS termination means the supervisor sees the
plaintext of every terminated connection. If any browser traffic were
routed through it, that includes the user's logged-in sessions — the same
escalation Q5 flagged. Mitigation is scoping (named endpoints only,
audit logging), not elimination. The host-side connector in this doc
never sees browser traffic at all, which remains its privacy advantage.
OpenShell mediation must be per-user opt-in.

**Verdict.** OpenShell is a credible, already-built answer to the
"egress seam" half of this spike — it implements the terminating-proxy
part better than anything we would build, and **we should not build a
custom TLS proxy**. But it is not a substitute for the grant model: its
placeholders are per-session, its response handling is unprojected, and
it does not cover SSH, device flows, or the desktop. Adopt it, if at
all, as a transport mediation layer under the host-side connector, after
a pilot passes the acceptance evidence in §5.

### 3. Desktop protected authentication

OpenShell's controls cover the workload (network, filesystem, process,
provider credentials). They do **not** cover the noVNC desktop browser
session: a password typed into the desktop browser is a logged-in user
session, not a proxied request, and no OpenShell policy reaches it.
Protected authentication therefore needs a separately isolated surface,
designed independently of the shell path:

- An owner-only browser session/profile outside the agent container (or
  an equivalent trusted-input overlay), preserving the general-purpose
  Linux desktop for everything else.
- During trusted credential entry and submit, suspend **all** agent
  observation and control: screenshots, recordings, DOM/accessibility,
  clipboard, and concurrent subagents. Ensure secrets are cleared before
  observation resumes.
- Restrict password reveal, browser debugging, password-manager views,
  browser storage, cookies, and direct process access inside the
  protected session. Keep protected sessions and capabilities scoped,
  auditable, and revocable.
- Treat a hostile page that renders sensitive material as an explicit
  limitation. Pixel masking alone is not a security boundary, and no
  universal "secret invisibility" claim is made for arbitrary websites or
  software.
- The same-origin desktop proxy question is part of #67's trust-boundary
  validation, not this spike.

### 4. Coordination with #55 and the vault

Secure agent-requested credential capture is #55's scope: a trusted
application UI delivers values straight to the vault without the value
entering model context, event payloads, or card payloads; the UI
confirms destination and scope, and supports revocation and rotation.
#20's broker consumes what #55 captures; neither half works alone —
capture without mediation still pipes the real value into the sandbox,
and mediation without trusted capture still needs the value to arrive
somehow. Vault encryption at rest (plaintext `0600` JSON today) remains
an open follow-up in both issues.

### 5. Acceptance evidence (what "done" must demonstrate)

With synthetic credentials only, on a disposable host:

1. A deliberately hostile agent can perform authorized CLI and browser
   tasks but cannot obtain the real secret through any agent-accessible
   surface: stdin, process memory/environ, files, environment, logs,
   transcripts, screenshots, response echo, redirects, or unauthorized
   egress.
2. Attempts to use a grant outside its authorized scope (account,
   operation, destination, expiry) fail, and the failure is
   distinguishable from an upstream authentication failure (Q4).
3. Revocation and rotation take effect: outstanding grants stop working,
   and a rotated credential invalidates previously issued placeholders.
4. Concurrent access does not widen the grant (one use means one use).
5. Screenshot / password-eye tests during protected desktop entry show
   no credential observable by the agent.
6. The approved-binary bypass from §2 is attempted end-to-end (an
   approved binary, a broad credential, a forbidden destination) and
   fails.

Credential confidentiality and authorized-action misuse are separate
properties: a test that shows the agent cannot *see* the secret says
nothing about whether it can *misuse* an authorized operation, and the
evidence must keep them apart.

### 6. Recommendation and implementation workstreams

**Recommendation (unchanged in direction, sharpened by the OpenShell
evaluation).** Build the Troubadour-native host-side connector with
single-use, operation-bound grants first (W1), GitHub first — it needs no
new runtime, keeps the existing per-account Docker sandbox, and its
per-operation grants are strictly stronger than OpenShell's per-session
placeholders. Pilot OpenShell in parallel (W2) as the general mediation
layer, and adopt it only if the pilot passes §5. Do not build a custom
TLS proxy. Do not migrate production as part of this spike.

| # | Workstream | Depends on | Notes |
| --- | --- | --- | --- |
| W1 | Host-side connector + grants, GitHub first | This decision | Prove synthetic injection at one fixed operation; ratify the provider operation, permission class, result projection and audit record; ship behind an account opt-in against a dedicated test account; migrate workflows one at a time with acceptance evidence. |
| W2 | OpenShell pilot (placeholder substitution, binary-scoped egress) | A disposable host with Docker/Podman | One provider, `protocol: rest`, `enforcement: audit` first, then `enforce`; verify git-over-HTTPS rewriting, token lifecycle, and the §2 bypass attempt. Adopt only on §5 evidence. Independent of W1 — W1 must not wait for it. |
| W3 | Desktop protected authentication surface | W1 design, #55 | Owner-only browser session, observation suspended during entry, secrets cleared before resumption. |
| W4 | Vault encryption at rest + trusted capture | #55 | Capture UI delivers straight to the vault; revocation and rotation. |
| W5 | Runtime isolation (Kata/gVisor/OpenShell + Kata) | #67 | Containment, not credentials — it leaves the stdin credential path in place until W1 migrates it. |

### 7. Prototype evidence — updated

The fixture at `tmp/credential-broker-spike.py` was recreated and re-run
2026-12-05 against `main` @ `d8a8944`: **7/7 checks pass** — valid grant
reaches the fixed destination with the synthetic credential, the private
upstream field is projected out, a consumed grant cannot be reused, and
wrong-account / wrong-operation / expired / unknown grants are rejected
before reaching the server. `tmp/` is gitignored, so the fixture is a
local throwaway, not committed evidence; the run above is the record.
The fixture exercises claim and response handling only. Production
deployment, OS isolation, TLS, provider auth and durable grant storage
remain for subsequent work, as do the OpenShell pilot (W2) and the §5
hostile-agent acceptance run.
