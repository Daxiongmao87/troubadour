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
