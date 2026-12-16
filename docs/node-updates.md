# Signed updates for Python nodes

A node owner can update a stopped [remote node](remote-nodes.md) under
the same user account. The operator publishes a reviewed package for the
enrolled server and platform. Installing a package grants it the rights
of the local user, including access to the device credential. Protect the
signing key accordingly.

This path uses Python 3.11 or later and the OpenSSL 3 command line with
Ed25519 support. Normal node operation still needs no pip packages.
Keep the original launcher and installation. Older installations without
a pinned key, HTTP servers and binary-only distributions still require
manual replacement. This procedure was exercised on Linux x86-64.
For an existing installation, follow the migration procedure below.

## Establish trust before enrollment

On an offline signing machine, create a protected private key and export
only its public part. For example, on a Unix system run

```sh
umask 077
openssl genpkey -algorithm Ed25519 -out signing.pem
openssl pkey -in signing.pem -pubout -outform DER -out ed25519.der
openssl dgst -sha256 ed25519.der
```

Keep the private key offline and back it up securely. Place the public
file in `node-releases/ed25519.der` beside the server database, inside
the node-releases directory. Download a fresh Python package through
Settings over trusted HTTPS. Before running it, verify the original
distribution and compare the public key fingerprint with the operator
over an independent channel. In the extracted directory run

```sh
python3 -c 'import hashlib,json; print(hashlib.sha256(bytes.fromhex(json.load(open("instance.json"))["update_key"])).hexdigest())'
```

The original distribution is the trust boundary. A compromised first
download could replace both the verifier and its key. The package HMAC
cannot independently authenticate an update to the node. Complete normal
browser enrollment. A later manifest cannot rotate this key. To change it,
repeat trusted provisioning and retire the old installation.

## Migrate an existing installation

If Settings shows no verified offer on a legacy installation, install
the trusted bootstrap once on that machine. Keep the same OS login,
Python interpreter, working directory, server URL and credential store.
Record the device ID, version, allowed paths and startup configuration.
Finish active work. Stop the existing process and suspend automatic
restart. Retain the previous installation and user profile for recovery.

Verify the new package and key as above. Extract into a separate directory.
Compare the old and new server addresses before starting the new code.
Move the old installation aside and place the new one at the original
path. Do not overwrite a running executable or move the user state into
the package. If the interpreter lives inside that directory, preserve the
interpreter and its environment. Use the same startup entry:

- Linux uses the user unit `troubadour-node.service`. Keep its interpreter
  and working directory. Start the unit again under the enrolled user.
- macOS uses the user LaunchAgent `org.troubadour.node`. Preserve the
  signed application and helper paths and their signing identities. This
  Python update procedure does not replace or re-sign native helpers.
  Verify OS consent locally. If permission is missing, stop and ask the
  user to review it in System Settings.
- Windows uses the logon task `TroubadourNode`. End the running task
  before replacing a legacy directory. If a file is locked, keep the
  existing installation and retry after the owning process exits.
  Subsequent signed releases switch a pointer between separate version
  directories and leave the old executable in place.

A foreground installation uses the original launcher. If a pairing prompt
appears, stop and check the account, credential store and server URL.
Confirm that the original device returns online with the intended version
and permissions, then choose its automatic update preference. If migration
fails, stop the replacement, restore the previous directory at the same
path and restart the same entry. Do not revoke or re-enroll the device.

## Publish an update

Build the platform package from the target server release. On the signing
machine review the exact ZIP, including the Python sources, launchers,
server origin, platform, pinned public key and numeric three-part version.
Use a higher version with changed contents. Prepare plain text release
notes and sign from the checkout with a new output directory, for example

```sh
python3 scripts/sign_node_release.py node.zip signing.pem notes.txt linux-x86_64
```

Transfer only the resulting directory to the server. Stage it alongside
the existing platform directory and publish it as
`node-releases/linux-x86_64` beside the database. Keep the previous set
for recovery. The three files are `release.json`, its detached Ed25519
signature `release.sig` and `node.zip`. A mixed set during publication
fails verification. The node authenticates each request with its enrolled
device token. The server selects the enrolled platform and refuses archive
downloads from a connected device. The client uses verified HTTPS and follows no redirect.

## Update from Settings

An online Python node with a provisioned updater checks the signed release
metadata on connection and during its existing heartbeat cycle. The node
reports a verified offer only for a newer version with a different payload.
Signed manifests must include the payload hash from the current signing
script. Regenerate older manifests before enabling this path.

Open **Settings → Nodes**, check the device name and versions, then read
the release notes. Choose **Update** on an idle node. An active reservation,
desktop lease, local interruption or outstanding operation prevents the
update. Let it finish and retry. A paused node must resume first. An offline
device must reconnect. Older nodes require a manual package replacement.
An incompatible release or invalid signature needs operator attention.

When multiple devices are eligible, **Update all eligible nodes** submits
the displayed releases together. Each device reports its own result. If a
device becomes busy or its offer changes, the server rejects that request.
Other devices can finish independently. Check the affected card and retry
when the device is idle.

Only the signed-in device owner can request the exact advertised digest.
The server stops assigning work before handing off on the authenticated
WebSocket. The client disconnects, verifies the release again, tests the
replacement and restarts in the same user session. No tool receives a
software installation command or a URL to execute. The archive endpoint
requires an offline node. Metadata is accessible while connected.

The progress bar indicates work in progress without estimating a percentage.
Settings checks for completion on its normal presence refresh. A successful
update requires a fresh connection from the same device reporting the
selected archive digest, expected version and nonempty capabilities.
A credential probe alone cannot mark success. A different reported version
records a failure. Check the operator's release and the local service before
retrying. If the node never reconnects, check it locally. The server keeps
the pending record until a reconnect or revocation. The audit log records
the request and reconnect outcome.

## Automatic updates

Settings discloses the default before pairing. Newly enrolled Python nodes
with signed updates enabled install verified releases when idle. A device paired again with signed update
support for the first time gets the disclosed default. Pairing again keeps
any explicit preference. Devices that do not pair again stay unchanged. Open the device in **Settings → Nodes**
and clear **Automatically update when idle** to require manual approval.

An offline device shows a queued check. On reconnect the device checks the
currently published release. A busy device checks again on its normal
heartbeat after work finishes. A withdrawn offer clears the queue. Turning
off automatic updates cancels a queued check. Revoking the device also
removes its policy. Neither action can undo an installation already sent
to the device. A failed digest requires a manual retry or a new release.

## Apply and recover

Finish outstanding work, stop the node and suspend any service that
automatically restarts it. From the original extracted directory run

```sh
python3 -m troubadour_node --apply-update
```

The client checks the signed origin, protocol, updater, rollback policy,
OS, architecture, version, length and SHA-256 before extracting into a
private staging directory. It checks package identity and file hashes,
then starts a fresh interpreter from the candidate. That process must
load the node, discover capabilities and receive an authenticated WSS
welcome for the existing device. Only then does an atomic rename switch
the active pointer under the user state directory. The original config,
credential store and server permissions stay in place.

Restart with the original launcher and confirm the reported version in
Settings. Re-enable the service if applicable. If verification or startup
fails, the previous version remains selected. Correct the reported error
and retry. After a hard interruption, check that the node and updater
are stopped before removing a stale empty `applying` lock directory under
the matching user-state `versions` subdirectory. Keep the active pointer
and release directories intact.

The probe checks startup and the enrolled connection. It cannot detect
a later runtime regression. Publish a corrected higher version in that
case. Redelivering an older signed package will fail the replay check.

Downloads are streamed under hard caps (manifest, signature, and the
signed archive size) under a download deadline a slow drip cannot stretch,
and extraction refuses oversized packages, so a compromised server cannot
fill the disk or hang the updater. If the active release directory is
missing or corrupt, the launcher falls back to the bootstrap installation instead of failing
forever, and a repair update can then apply. To roll back manually, stop
the node and rewrite the `active` marker under the matching `versions`
subdirectory to the digest name of a retained previous release directory,
then restart with the original launcher.
