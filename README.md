# SciRIC Unified Core

SciRIC Unified Core 0.1.8 Open Beta installs a local command line, Codex
marketplace and versioned module registry. This public edition contains
26 capabilities from CRO, CEE and its two Builders, APS, BSS and Editorial
Board. The public profile is independent of the existing private SciRIC
profile and its excluded components.

## macOS installation

Use native Codex, Python 3.14, Node.js with npm, and FFmpeg with FFprobe.
APS rendering also uses LibreOffice and Poppler. Verify the release ZIP
checksum, then use a dedicated home and state directory:

```sh
export CODEX_HOME="$HOME/.codex-sciric-open-beta"
export SCIRIC_STATE="$HOME/.local/share/sciric-open-beta"
python3 SciRIC-Core-0.1.8.zip install --sha256 SHA256_FROM_RELEASE
"$SCIRIC_STATE/bin/sciric" doctor
```

Use the same profile when opening Codex. Review new hook definitions in the
native Codex interface. A native host claims a task and supplies its actual
result, with artifacts, errors or a checkpoint. A route alone does not
complete a task.

Use `sciric rollback` to restore the previous installed release and
`sciric uninstall` to remove the Core registration. Retain project data and
the separate private profile. The manifest and lock bind every bundled
component. Windows native and Linux are not verified for this Open Beta.

## Verification and license

Run `python3 -B -m unittest discover -s tests` on the macOS test host.
Use synthetic inputs when filing an issue. Keep route receipts, research
data and credentials out of issue attachments. First-party source is MIT.
Dependency binaries and separately licensed model assets are not bundled.
