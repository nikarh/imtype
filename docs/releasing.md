# Releasing

## How a release happens

1. Run the **Create a release PR** workflow (Actions → Create a release PR → patch / minor / major). It bumps the
   version in `Cargo.toml`, regenerates `CHANGELOG.md` with git-cliff from the conventional commits, and opens a pull
   request titled `Release vX.Y.Z` with the release notes as its body.
2. Review and merge it. The **Release** workflow tags the merge commit, creates the GitHub release with the notes,
   and starts Publish.
3. The **Publish** workflow builds imtype for x86_64 and aarch64 with zig and cargo-auditable, which embeds the list of
   crates in the binary, twice each: linked against glibc 2.28, and static with musl and mimalloc. It checks that the
   glibc builds need no newer glibc and no library but glibc's own, and that the musl builds are static. It packs each
   into a `.tar.gz` with its SBOM, signs GitHub attestations of the provenance and the SBOM of each archive, writes
   `SHA256SUMS` and its GPG signature, and uploads them to the release.

Every push to `main` also updates the `latest` pre-release (the **Latest** workflow): the tag moves to the new
commit, the notes list the unreleased changes, and Publish uploads the same files, signed the same way, with the
version marked as a build of main (`0.1.1-dev.205+abc1234`: the commits up to it, so it grows with every push, and
the commit; from `IMTYPE_VERSION_SUFFIX`). The pre-release is never marked as GitHub's latest release, so
`releases/latest` keeps pointing at the newest `vX.Y.Z`.

Asset names never change, so `https://github.com/nikarh/imtype/releases/latest/download/<name>` always points at the
newest file:

| Asset | Contents |
| --- | --- |
| `imtype-<x86_64\|aarch64>-linux-gnu.tar.gz` | Linked against glibc (2.28 or later: RHEL/Alma/Rocky 8, Debian 10, Ubuntu 18.10 and newer) |
| `imtype-<x86_64\|aarch64>-linux-musl.tar.gz` | Static (musl, with mimalloc) |
| `<archive>.spdx.json` | The SBOM of each archive (SPDX 2.3 JSON, by Syft): the crates its binary is built from |
| `SHA256SUMS`, `SHA256SUMS.asc` | Checksums of all of the above and their detached GPG signature |

Each archive is flat: `imtype` (mode 0755), `README.md`, `CHANGELOG.md`, `LICENSE-MIT` and `LICENSE-APACHE`, so
`curl -fL <url> | tar xz imtype` extracts the executable. Publish deletes any file a release has that the new build
doesn't, so older names go away from `latest` too.

Dependabot proposes an update only once it is a week old, and its pull requests are merged by the **Auto-merge**
workflow once every required check is green, except updates of GitHub Actions, which are merged by hand.

### Credentials

The workflows act with their own `GITHUB_TOKEN`, which is good for one repository and one run: no credential outlives
a run or reaches another repository. Its events start no workflows, so each workflow starts the next itself: Release
calls Publish, Latest calls Publish, and Create a release PR approves the checks of the pull request it opens (GitHub
holds them for approval, as an outside contributor's).

Publish keeps the tools apart from the credentials, one per job: the build (cargo, zig, syft) runs with a read-only
token and no secrets; the attestations, the signing (gpg, with no token at all) and the upload (gh) each get only what
they need, and run nothing else. It publishes only a tag whose commit is on `main`.

## One-time setup

### The `release` environment

The `release` environment (Settings → Environments) only allows the `main` branch and `v*` tags, and holds the
signing key, used by Publish's sign job alone:

| Secret | Value |
| --- | --- |
| `GPG_PRIVATE_KEY` | ASCII armored private key that signs `SHA256SUMS` |
| `GPG_PASSPHRASE` | Its passphrase |

### GPG signing key

"imtype releases" (`6D36071814C1F6E61DEB54CEB6E1DAE92F5632C8`, ed25519, until 2029-12-18) is in the maintainer's GPG
keyring, its passphrase in the desktop keyring (`secret-tool lookup service imtype-release-gpg`). The public key is
[`signing-key.asc`](signing-key.asc). To set the secrets again:

```sh
secret-tool lookup service imtype-release-gpg | gh secret set GPG_PASSPHRASE --env release --repo nikarh/imtype
secret-tool lookup service imtype-release-gpg \
  | gpg --batch --pinentry-mode loopback --passphrase-fd 0 --armor \
    --export-secret-keys 6D36071814C1F6E61DEB54CEB6E1DAE92F5632C8 \
  | gh secret set GPG_PRIVATE_KEY --env release --repo nikarh/imtype
```
