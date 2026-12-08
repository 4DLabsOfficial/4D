# Snapshot migration and synchronization

Only the source repository's `3dgs/` directory and its submodule declarations
are imported. The original commit graph and commit messages are not imported.
The destination's existing initial commit is retained. Referenced upstream
submodules retain their own upstream identities and history when cloned.

Documentation is retained in English. Public phase labels are English; the
legacy catalog filename remains unchanged for compatibility. The associated
API assertions follow the English labels. Historical diagnostic parsers still
recognize legacy messages through Unicode escapes; this preserves compatibility
without introducing non-English prose in source files.

Internal APK/IPA installers, the restricted retired depth model, and private
asset archives are excluded. Installer documentation/checksum records may refer
to omitted binaries; those are historical records, not public download offers.
The current Apache-licensed bundled mobile-depth models and their notices remain.

## Local automatic publication

On the configured source checkout, commits and merges into `main` trigger a
local Git hook. It exports committed `3dgs/` content only, preserves gitlinks,
creates an English snapshot commit when content changes, and pushes normally to
this repository. Other branches and unrelated source directories are excluded.
This is a local hook, not a GitHub-hosted workflow: other developers' clones do
not automatically inherit it, and an offline machine cannot publish.

Approved English translations are bound to their original source blob IDs.
Unchanged source documents reuse those translations. A changed translated file
requires a new reviewed English overlay; new non-English text is rejected.
Synchronization never automatically deletes untranslated documentation or
publishes it untranslated. Installer/private-asset exclusions apply every time.

A failed synchronization does not undo the source commit. Network failures are
reported and can be retried. Independent changes to official `3dgs/` or its
submodule declarations require reconciliation; no force-push is used. Root-level
files outside the managed snapshot are preserved. The dedicated publication
checkout must remain clean and must not initialize submodules before syncing.

Local hook state, overlays, and retry instructions are kept in the source Git
metadata directory under `official-3dgs-sync/`; no credentials are stored there.
Git uses the machine's configured credential helper.

## Public privacy review

The public working tree uses project-owned app namespaces, neutral developer
paths, and documentation-only endpoint placeholders. Historical build reports
have been anonymized; their package identifiers and paths are not deployment
receipts for the public builds. Required upstream attribution is retained.

The configured local exporter now rejects previously identified private markers
before writing or pushing a snapshot. The public namespace/path changes must be
reconciled with the source export before automated publication can resume; do not
bypass the privacy guard or overwrite the reviewed public tree with an older
snapshot. This review does not rewrite existing public commit history.
