# Releasing

## How a release happens

1. Run the **Create a release PR** workflow (Actions → Create a release PR → patch / minor / major). It bumps the
   version in `Cargo.toml`, regenerates `CHANGELOG.md` with git-cliff from the conventional commits, and opens a pull
   request titled `Release vX.Y.Z` with the release notes as its body.
2. Review and merge it. The **Release** workflow tags the merge commit and creates the GitHub release with the notes.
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

Dependabot's pull requests are merged by the **Auto-merge** workflow once every required check is green.

## One-time setup

### Release bot and the `release` environment

The release workflows act as a GitHub App (`nikarh-release-bot`), like the other nikarh repositories: the app needs
*Contents* and *Pull requests* read & write, and to be installed on the repository. The `release` environment
(Settings → Environments) only allows the `main` and `release` branches and `v*` tags, and holds these secrets:

| Secret | Value |
| --- | --- |
| `APP_CLIENT_ID` | The app's client ID (`Iv…`, on the app's settings page) |
| `APP_PRIVATE_KEY` | A private key of the app (PEM) |
| `GPG_PRIVATE_KEY` | ASCII armored private key that signs `SHA256SUMS` |
| `GPG_PASSPHRASE` | Its passphrase |

```sh
gh secret set APP_CLIENT_ID --env release --repo nikarh/imtype --body <client id>
gh secret set APP_PRIVATE_KEY --env release --repo nikarh/imtype < release-bot.private-key.pem
```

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
