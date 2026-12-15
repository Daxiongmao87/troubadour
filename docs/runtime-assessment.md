# Runtime assessment for #67

Keep untrusted shared-host beta access closed. A compromised account desktop
could affect its own files and processes. Protect other accounts, host services,
private networks, the control plane and provider credentials independently.
The app and sandbox share a desktop proxy origin, so changing the kernel
boundary alone leaves a separate browser trust question.

## Establish the baseline

An empty `TROUBADOUR_SANDBOX_RUNTIME` selects the daemon default. A configured
name goes to Docker when creating the account container. Compare the daemon's
registered runtimes and the container's actual runtime after creation:

    docker info -f '{{json .Runtimes}}'
    docker inspect -f '{{.HostConfig.Runtime}}' <account-container>

A container keeps the runtime it was created with until it is recreated, so a
runtime registered later only reaches containers created after it, and an
existing desktop can predate the configuration change. The mocked command
check in `tests/test_access_invites_ssrf_ui.py` only verifies the arguments.

On a disposable host, use the read-only `scripts/sandbox_firewall.sh status`
with the sandbox network name. It lists the input and egress chains for
IPv4 and IPv6 and checks for the tagged bridge jumps. A nonzero exit means
at least one lookup failed, including when the family or tool is unavailable.
Keep the error. Missing privilege, missing rules and an unavailable backend
require different follow-up. Even a zero exit only verifies those queries: it
does not prove every expected rule is present (one tagged rule per chain is
enough to pass) or prove the rule order. Review the contents, parent rule
order, bridge filtering and effective policy on the actual host. No packet
filtering changes are made by status.

## Deployment choices

| Candidate | Boundary | What the operator still needs to validate |
| --- | --- | --- |
| Existing Docker with runc | Containers share the host kernel | Per-account storage, effective resource settings and host filtering |
| Docker with [gVisor](https://gvisor.dev/docs/architecture_guide/intro/) | A userspace application kernel, optionally using KVM | Registered runsc runtime, desktop compatibility and performance |
| [Kata](https://katacontainers.io/) | Hardware virtualization and a separate guest kernel | Supported runtime integration, virtualization access, memory and persistent mounts |
| [OpenShell local drivers](https://docs.nvidia.com/openshell/latest/how-it-works/sandboxes/runtimes) | Docker or Podman with managed policy, or a MicroVM requiring KVM on Linux | Account lifecycle adapter, persistent storage, proxy and desktop compatibility |
| OpenShell with Kata | The documented Kubernetes driver accepts a pod runtime class. NVIDIA also describes [Kata on OpenShift](https://docs.nvidia.com/reference-architectures/secure-agent-workspace-reference-design/openshift-virtualization-reference-implementation). | Configured runtime class, cluster operations and a separate persistence test |

The [OpenShell project](https://github.com/ai-openshell/openshell) and Kata
publish under Apache 2.0. The OpenShell v0.1.12 runtime guide demonstrates the
Kubernetes route. It does not establish a supported direct Docker driver and
Kata pairing. Do not require a cluster for the existing self-hosted install.
Evaluate local policy mediation and guest isolation independently before
considering the combined deployment. Keep provider material outside the
workload per the [credential assessment](credential-broker-spike.md) and
[OpenShell controls](https://docs.nvidia.com/openshell/latest/security/best-practices).

## Remaining gate

Compare each candidate against the same disposable baseline. Record versions,
cold start, idle memory, browser interaction latency, noVNC reconnect, persistence
after restart and rebuild, and recovery on runtime or broker failure. Use
synthetic credentials only. Reuse the #20 broker checks and require independent
review of isolation and revocation before changing any default. Reject a failed
candidate without falling back automatically. Preserve the original account data,
discard the test environment and verify recovery from a separate copy.

The status regression tests use substitute commands. No hardened runtime,
credential mediation or policy enforcement is certified by those results.
