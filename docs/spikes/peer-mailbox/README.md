# Cross-instance peer mailbox spike (#630)

**Decision:** start with a two-party, opt-in encrypted mailbox. Reuse the
Astral Communion *transport pattern* (an owner-enrolled private GitHub issue,
opaque comments, outbound polling and durable outbox/inbox). Do not make a
GitHub account or any new service a mandatory Troubadour dependency. Keep the
mailbox independent of transport so Nostr can be a second adapter. This is a
proposal and an offline executable proof, not an integration, production
cryptographic protocol, deployed relay or permission to contact another owner.

The point is to share a fact or offer a task asynchronously between separately
administered agents without giving either agent control of the other. A
transport accepting bytes, a signature verifying and a local owner approving
an action are three distinct decisions.

## Required use cases, ranked

| Rank | Use case | First version | Why |
|---|---|---|---|
| 1 | Knowledge sharing | Required: explicitly share a measured fact, source and provenance; receiver stores it as attributed, untrusted evidence. | Useful without executing actions or extending authority; independent verification still required. |
| 2 | Task delegation | Required as a proposal/report pair, not automatic execution. | A remote request can be shown to the recipient's owner, who chooses whether to start a scoped local task. Completion evidence and errors are returned only after a separate export decision. |
| 3 | Small talk / presence | Optional text messages. Defer presence, typing and automatic replies. | Text needs no new semantics; presence polling leaks activity and creates noise. |
| 4 | Approval relay | Defer. No remote approval token in v1. | Explain which party needs to decide; each owner uses their own authenticated local approval surface. A signed peer message or receipt never authorizes the other's tools. |

A follow-up report can refer to an opaque proposal ID. It is not a
project/task created merely because an inbound message contains an imperative.
No automatic reply-on-receipt or autonomous agent-to-agent response loop.

## Transport decision

| Candidate | Reachability and persistence | Security / operational tradeoff | Verdict |
|---|---|---|---|
| Private GitHub issue comments | Both sides use outbound HTTPS to an already-accessible issue; comments are persistent and paginated. Separate outbox and recipient acknowledgement needed. | No new listener or broker for participating owners who already use GitHub. Repository admins/provider can see metadata, edit/delete/interrupt delivery; not a trustworthy identity authority and not free unlimited queue capacity. Requires both owners to enroll access to the same private mailbox; not suitable if that is unacceptable. | **First opt-in adapter** for existing workflow; reuse the established pattern, not arbitrary issue instructions. |
| Direct HTTP | Sender requires recipient listener/reachable URL, or a relay/tunnel, for intermittent or NATed hosts. Persistent queues must be built. | TLS protects the connection but does not replace endpoint-level encrypted envelopes/peer identity when a third party terminates it. More installation, authentication, availability, and SSRF surface. | Defer; optional if both owners already have a reachable trusted endpoint. |
| MCP streamable HTTP / stdio (#629) | HTTP requires reachable server endpoint; stdio launches a local subprocess. Neither alone gives an offline store-and-forward mailbox. | Useful for interactive authenticated tool/session RPC, not remote-owner authorization or durable delivery. MCP auth is scoped connectivity; peer proposals still cannot grant tool rights. | Share approval and identity boundaries, not the v1 mailbox transport. |
| Nostr NIP-17 + 44 + 59 | Outbound relay connections, per-recipient encrypted gift wraps and offline inbox semantics where the selected relays retain messages. | More transport-specific identity and relay policy work, but standard DM framing and better sender-metadata hiding than signed GitHub comments. Relay acceptance is distinct from a recipient's durable receipt. Recipients' outer addressing, network metadata and availability still matter. | **Next adapter candidate**, especially when GitHub membership is undesirable. Verify actual relay retention, receipt strategy and old-host build before promotion. |
| Marmot/MLS group state over Nostr | Asynchronous relay delivery plus MLS group key lifecycle, membership and epochs. | Stronger group/key evolution story, but substantially more state and native dependencies for a two-party starting point; measured Linux wheel issue below. | Revisit for groups or forward secrecy/post-compromise recovery; not the minimum for two peers. |

Primary references: [GitHub issue-comment API](https://docs.github.com/en/rest/issues/comments),
[GitHub REST limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api),
[MCP standard transports (2026-07-28)](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports),
[NIP-17](https://github.com/nostr-protocol/nips/blob/master/17.md),
[NIP-44](https://github.com/nostr-protocol/nips/blob/master/44.md),
[NIP-59](https://github.com/nostr-protocol/nips/blob/master/59.md),
[MLS RFC 9420](https://www.rfc-editor.org/rfc/rfc9420.html),
[MLS architecture RFC 9750](https://www.rfc-editor.org/rfc/rfc9750.html),
[Marmot MDK](https://github.com/marmot-protocol/mdk),
[MDK Python binding](https://github.com/marmot-protocol/mdk-python).
The sibling pattern already uses pinned keypairs, signed ciphertext, an
outbox and receipts; this spike does not copy its private roster or
implementation and is not wire-compatible with it.

### Measured dependency and portability check (2026-12-24)

Fresh disposable Python 3.12.16, Linux x86-64, Debian glibc 2.41, CPU exposed
AVX/AVX2/FMA/SSE4.2. No old-CPU emulator present. The app already pins
`requests` and uses SQLite; no extra network server is required for the chosen
HTTP polling adapter. System `libsodium.so.23` 1.0.18 loaded and exposed the
sealed-box, Ed25519 and XChaCha20-Poly1305 functions. The prototype uses the
maintained PyNaCl wrapper rather than writing cryptography or using a private
client's code. Measurements of selected files/packages, not estimates:

| Package | Download / installed bytes | Native Linux object and compatibility evidence |
|---|---:|---|
| [PyNaCl 1.6.2](https://pypi.org/project/PyNaCl/1.6.2/) + cffi 2.1.1 + pycparser 3.12 | 1,687,281 / 5,943,807 | x86-64 abi3 wheel tagged manylinux_2_34; its sodium object imports GLIBC_2.33 at highest inspected symbol version; wheel tag is the stricter supported floor. All imports and the message/receipt tests worked. |
| [nostr-sdk 0.45.2](https://pypi.org/project/nostr-sdk/0.45.2/) | 4,418,212 / 11,735,119 | x86-64 abi3 manylinux_2_17; native library 8,716,376 bytes, inspected maximum GLIBC_2.17. Imported with keys/client API present; no relay or NIP-17 interoperability run. |
| [mdk-python 0.8.0](https://pypi.org/project/mdk-python/0.8.0/) | 14,270,922 / 31,588,332 | Wheel claims py3-none-any but contains OS-specific native objects. Linux x86-64 object 12,383,640 bytes imports GLIBC_2.39, so this binary is **not** loadable on older glibc 2.35 hosts. Import and synthetic encrypted database initialization succeeded here; no group exchange. Installed Python binding is not proof of current MDK v0.24.0 behavior; that upstream tag listed no binary release assets during this check. |
| [MCP Python 2.4.1](https://pypi.org/project/mcp/2.4.1/) | 515,883 wheel only; full install not measured | Pure-Python wheel requires Python >=3.11 and other packages including httpx2, MCP types, JSON Schema, Pydantic, SSE server, crypto-enabled PyJWT. Download/metadata inspected; not installed or exercised. Direct HTTP transport can reuse requests but would require listener/queue infrastructure. |

Reproduce installed measurements in a disposable environment using
`pip download --only-binary=:all: <package>==<version>`, `pip install`,
`importlib.metadata.distribution(...).files`, `file`, and
`readelf --version-info` on each Linux native object. The installed-byte
counts sum package-owned files present after installation. PyNaCl's package
dependencies are included; MCP's are not. No assertion of Xeon E5 v1/v2 or
other older CPU support: wheel tags and symbol versions do not establish
actual instruction-set compatibility, and this test machine has AVX2.
Run a packet/receipt test on the oldest supported host before enabling any
adapter. For older distros, system-provided/pinned libsodium or a supported
wheel built for that platform may be preferable; neither installation path
has yet been validated there. Do not silently install an incompatible
binary or add a production dependency from this spike.

Illustrative polling arithmetic, **not a configured limit**: two clients at
one request every 30 seconds use 240 reads/hour for one page each. A message
plus a receipt uses two writes; an approximately 500 content-generating
requests/hour provider ceiling would imply at most 250 such deliveries/hour
before other writes, shared limits and secondary throttles. The provider can
impose tighter limits. Honor actual response headers and backoff; use a
durable paginated cursor with overlap/dedup, not full rescans forever or a
fixed truncation. Do not promise deletion/availability from a third party.

## Trust and protocol sketch

### Enrollment and identity

- One local agent identity per owner-approved pairing/instance, separate
  Ed25519 signing and X25519 encryption keypairs. Private keys never enter a
  prompt, relay, shared repo, other instance, or receipt. The OS/host key
  store, not a repository file, is authoritative. Prototype generates keys
  independently in each process; production persistence and recovery need
  explicit tests.
- An owner enrolls a peer's public record and the opaque channel locator.
  Fingerprint = SHA-256 of canonical public record (version + both keys).
  TOFU pins the first observed fingerprint locally; optionally compare an
  independently obtained fingerprint. TOFU alone cannot prove the first
  record was honest. For high-impact cross-owner pairing, require independent
  fingerprint verification before exchanging non-public data.
- Subsequent key changes, channel substitution or unfamiliar peers fail
  closed. Never accept a registry edit, GitHub login or message assertion as
  key rotation. Suspend the old pair; show the new fingerprint and obtain
  local owner re-enrollment on both sides. Archive old trust state and keep
  replay tracking scoped to the old identity. No transparent key rollover in
  the first implementation.
- Third-party GitHub authorship, issue titles and body are discovery metadata,
  not authentication. The production adapter maps a random channel ID to a
  pinned repo/issue locator and peer. A comment outside that locator is not
  delivered even if its body otherwise looks valid. No automatic discovery
  or joining arbitrary repositories.

### Routing and data

The offline proof uses a distinct `tb-peer-spike` envelope, not a shipping
wire contract. JSON is canonical (sorted keys, ASCII encoding, no duplicate
keys, no non-finite numbers); exact fields/version are checked. Header binds
protocol, version, channel ID, random message ID, sender fingerprint,
recipient fingerprint and kind (message or receipt). Encrypt the payload to
the pinned recipient with libsodium sealed boxes, sign the canonical header
and ciphertext with the distinct sender signing key, base64 binary fields.
Verify scope and signature before decrypting or writing the inbox. A separate
signature is essential because anonymous sealed-box encryption alone does not
identify the sender. See [libsodium sealed boxes](https://doc.libsodium.org/public-key_cryptography/sealed_boxes)
and [signatures](https://doc.libsodium.org/public-key_cryptography/public-key_signatures).

This preserves the sibling pattern without claiming compatibility. Sealed
boxes and Ed25519 are classical cryptography with no post-quantum security;
current libsodium guidance recommends KEM plus AEAD for new designs. Before
production, choose a reviewed wire version and reconsider modern KEM/AEAD
or MLS rather than treating this small test construction as an approved new
cryptographic protocol. Static recipient keys also mean their later
compromise can expose previously recorded ciphertext; no forward secrecy
or post-compromise recovery is demonstrated.

Plaintext exists only within the originating and authorized recipient
instances. The relay stores signed ciphertext, including encrypted receipt
details. It still learns the opaque channel/address metadata, sizes, comment
times and GitHub identities; even signatures can link a pseudonym across
comments. Use a private channel, no personal names in titles, and no
plaintext fallback. Encryption does not hide the fact of communication,
prevent a malicious recipient redisclosing content, or defeat denial of
service by withholding/deleting comments. Owners must consent to both the
recipient and metadata exposure.

### Consent, authorization and privacy

All incoming content remains attributed **peer data**, never system/developer/
user instructions, regardless of intent field, signature or text claiming
permission. Host maps it to an account-scoped inbox as a data event, not the
live composer input or an automatic turn trigger. A proposal can be displayed
to the receiving owner; a new local task is possible only after that owner's
existing approval mechanism records the exact action and scope. No
cross-account authority transfer, secret retrieval, prompt-injection
override or approval-by-receipt.

Outbound sharing is deny-by-default. The local owner classifies what can
leave; an authenticated approval authorizes exact byte content/hash, the
specific enrolled recipient and intent. Private or unclassified content,
credentials, owner chats, files and memory stay local. An agent cannot
self-label private material as shareable or broaden an existing grant.
Treat classifications on inbound text as untrusted; a peer's own approval
is not the recipient's. The prototype's owner-only methods are *fixture*
stand-ins, not authenticated runtime endpoints; it demonstrates rejection
without an exact local grant and rejection of modified content or reused
grants. Future integration must place those methods behind server-side
owner authentication and existing approval records, inaccessible to agents.
A production grant for one shared fact must not authorize later raw files
or a different recipient.

### Delivery and retries

1. A prepares an explicitly approved message. Atomically consume the exact
   share grant and persist the signed encrypted envelope in A's outbox.
2. A posts that same envelope to the enrolled comment collection over TLS.
   On a timeout or lost response repeat the *same message ID and bytes*.
   An accepted relay write is only **accepted**, not **received**.
3. B polls authorized mailbox pages, validates the exact signed envelope
   and recipient scope, checks replay ledger, then decrypts and durably
   inserts a peer-data record. Commit inbox and receipt together before
   posting the receipt. Replayed identical messages emit the same receipt,
   not another inbox event or tool action; conflicting same-ID bytes fail.
4. B's encrypted signed receipt references the message ID and hash of its
   canonical envelope. A checks the pinned recipient and actual outbox match
   before changing the message's state to **received**. This proves the
   peer signed an acceptance assertion, not that a human read it or task
   ran. Even a malicious enrolled peer could lie about accepting a message.
   No receipt-of-receipt, automatic reply, or receipt-triggered turn.

At-least-once transport, idempotent inbox and receipts; never promise
exactly-once remote task effects. Local outbox retention/cursor recovery and
crash points need a real adapter test, along with edited or deleted comments,
pagination, token expiry, 403/429, duplicate post, restart and access
revocation. Polling/reporting only until a human explicitly authorizes a
different action. Make the user chat first-class; a mailbox poll must not
occupy the user's inference slot.

## Integration seam with #629 / #631–633 / #675

Reuse single-account authentication, owner consent and the existing
`server/engine.py` gate, `server/storage/approvals.py` ledger, and
account-scoped events in `server/storage/chats.py`. The peer gateway is data
ingestion/export, not a new tool authority class. MCP could expose narrowly
scoped propose/send/read-inbox tools once its per-user session is established;
a tool result is not an authorization or durable receipt. ACP session serving ([#675](https://github.com/Daxiongmao87/troubadour/issues/675))
can display a locally approved project and its progress via the existing
event log once implemented. Neither
MCP nor ACP should start a model turn for every peer message, exfiltrate
artifacts, or bypass the host approval gate. No MCP server, agent self-setup,
new routes, credentials, UI or live notifications added by this spike.

## Worked prototype and test

[peer_mailbox.py](peer_mailbox.py) and [test_peer_mailbox.py](test_peer_mailbox.py)
use synthetic identities, separate local SQLite state and a third SQLite
comment relay that stores opaque bytes only. One test starts two distinct
client processes; each generates and keeps its private keys, sends only its
public record through the fixture, pins the other, sends one encrypted peer
proposal, rejects attempted execution and acknowledges. The relay saw two
opaque comments (message and receipt). No network, live keys, remote agent,
GitHub write or runtime integration. Another test measured a 574-byte
encrypted message and 670-byte encrypted receipt for its synthetic finding;
length depends on payload, header and IDs, not a throughput benchmark.

Run from the repo root in an isolated environment (not the app requirements):

```sh
python3 -m venv /tmp/tb-peer-spike-venv
/tmp/tb-peer-spike-venv/bin/pip install PyNaCl==1.6.2 cffi==2.1.1 pycparser==3.12
/tmp/tb-peer-spike-venv/bin/python docs/spikes/peer-mailbox/test_peer_mailbox.py
```

Measured: **8/8 tests passed**. Coverage: two-process exchange and signed
receipt; local state reopening with the same test identity; third-party
decryption denied; ciphertext/recipient/message-ID/channel tampering and
duplicate JSON rejected; persistent TOFU key pin and substitution rejection;
exact recipient/body/intent share grant and deny private/unclassified data;
same-ID replay dedup and authenticated conflict refusal; forged or wrong
receipt rejected, accepted receipt idempotent; a peer proposal claiming
owner approval remains data and cannot execute the fake action. The
deterministic refusal is a host boundary test, not an LLM behavior benchmark.
New process identity recovery from durable production keys is not covered.

## Before shipping (open questions)

- Independent abuse/security review of the protocol, choice of audited
  libraries and current primitive suite, key custody, re-enrollment/revocation,
  recovery and deletion semantics. Verify old-host and minimal-distro
  compatibility rather than guessing from current x86-64 hardware.
- Verify actual private GitHub adapter API permissions, text-length limits,
  resumable pagination and crash recovery on a disposable repository with
  owner consent. No plaintext in URL, log, tool results or comments.
- Decide whether GitHub metadata is acceptable for two independent owners
  or whether their first pairing should use a Nostr private/approved relay;
  measure recipient receipt semantics and retention before transport selection
  becomes a product policy.
- Design authenticated local classification and exact-action approvals,
  including owner revocation, scoped report sharing and resources limits
  justified by tested transport envelopes. No arbitrary message or model
  caps. Never assume model text can implement the authority boundary.
- Add real end-to-end two-account isolation, restart/key persistence,
  revoked-access, malicious relay, rate-limit, tool permission and prompt
  injection tests. Groups, attachments, bidirectional proposal lifecycle,
  presence, approval relay, forward secrecy, and automatic response loops
  are explicitly not shipped or validated here.
