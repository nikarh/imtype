#!/usr/bin/env bash
# Release builds of imtype, each twice: linked against glibc (imtype-<arch>-linux-gnu.tar.gz, needs glibc 2.28 or
# later: RHEL/Alma/Rocky 8, Debian 10, Ubuntu 18.10 and newer) and static with musl (imtype-<arch>-linux-musl.tar.gz,
# with mimalloc in place of musl's allocator). The release files, in out/, are only these archives, flat
# (`tar xz imtype` extracts the binary): the binary, the README, the changelog and the licenses, and the SBOM of each,
# <archive>.spdx.json. Each binary carries the list of crates it was built from (cargo-auditable's .dep-v0 section),
# which `cargo audit bin`, Syft, Trivy and Grype read; the SBOM is Syft's reading of it.
#
#   scripts/package.sh [x86_64|aarch64]...    (default: both)
#
# Needs zig, cargo-zigbuild, cargo-auditable and syft (mise run package installs them), and jq.
set -euo pipefail
cd "$(dirname "$0")/.."
(($#)) || set -- x86_64 aarch64
glibc=2.28
version=$(cargo pkgid | sed 's/.*[#@]//')${IMTYPE_VERSION_SUFFIX:-}
mtime=$(git log -1 --format=%ct 2>/dev/null || echo 0)
[[ -f CHANGELOG.md ]] || git cliff --offline -o CHANGELOG.md
rm -rf out target/package
mkdir -p out
for arch in "$@"; do
  case "${arch}" in
    x86_64 | aarch64) ;;
    *) echo "unknown architecture: ${arch}" >&2 && exit 2 ;;
  esac
  musl=${arch}-unknown-linux-musl
  gnu=${arch}-unknown-linux-gnu
  rustup target add "${musl}" "${gnu}" >/dev/null
  # cargo auditable runs `cargo zigbuild` with itself as rustc's wrapper, which embeds the dependency list.
  cargo auditable zigbuild --locked --release --target "${musl}"
  # The suffix sets the oldest glibc the binary runs with.
  cargo auditable zigbuild --locked --release --target "${gnu}.${glibc}"

  # The glibc build must run on that glibc: no symbol of a newer version, and no library but glibc's own.
  gnu_binary=target/${gnu}/release/imtype
  newest=$(objdump -T "${gnu_binary}" | grep -o 'GLIBC_[0-9.]*' | sed 's/GLIBC_//' | sort -uV | tail -1)
  if [[ $(printf '%s\n' "${newest}" "${glibc}" | sort -V | tail -1) != "${glibc}" ]]; then
    echo "${gnu_binary} needs glibc ${newest}, newer than ${glibc}" >&2
    exit 1
  fi
  other=$(readelf -dW "${gnu_binary}" | sed -n 's/.*(NEEDED).*\[\(.*\)\]$/\1/p' \
    | grep -Ev '^(libc\.so\.6|libm\.so\.6|libpthread\.so\.0|libdl\.so\.2|librt\.so\.1|ld-linux.*)$' || true)
  if [[ -n "${other}" ]]; then
    echo "${gnu_binary} links libraries other than glibc's:" ${other} >&2
    exit 1
  fi
  musl_binary=target/${musl}/release/imtype
  # grep reads to the end in these checks: with -q it stops at the first match, and the command writing to it, cut
  # off, fails the pipeline under pipefail
  if readelf -lW "${musl_binary}" | grep INTERP > /dev/null; then echo "${musl_binary} isn't static" >&2; exit 1; fi
  # Stripped, so by mimalloc's option names.
  strings "${musl_binary}" | grep mimalloc > /dev/null || { echo "${musl_binary} doesn't have mimalloc" >&2; exit 1; }
  for binary in "${musl_binary}" "${gnu_binary}"; do
    readelf -S -W "${binary}" | grep ' \.dep-v0 ' > /dev/null || { echo "${binary} has no dependency list" >&2; exit 1; }
  done

  for libc in gnu musl; do
    binary=target/${arch}-unknown-linux-${libc}/release/imtype
    if [[ "${arch}" == "$(uname -m)" ]]; then
      reported=$("${binary}" --version | awk '{print $2}')
      [[ "${reported}" == "${version}" ]] || { echo "${binary} is ${reported}, expected ${version}" >&2; exit 1; }
    fi
    name=imtype-${arch}-linux-${libc}
    stage=target/package/${name}
    mkdir -p "${stage}"
    install -m 0755 "${binary}" "${stage}/imtype"
    install -m 0644 README.md CHANGELOG.md LICENSE-MIT LICENSE-APACHE "${stage}/"
    # The same files give the same archive: no owner, times or order of the machine it was made on.
    tar -C "${stage}" --owner=0 --group=0 --numeric-owner --sort=name --mtime="@${mtime}" -c imtype README.md \
      CHANGELOG.md LICENSE-MIT LICENSE-APACHE | gzip -9n > "out/${name}.tar.gz"
    sbom=out/${name}.tar.gz.spdx.json
    SYFT_CHECK_FOR_APP_UPDATE=false syft scan -q "out/${name}.tar.gz" -o "spdx-json=${sbom}"
    jq -e '[.packages[] | select(.name == "imtype")] | length == 1' "${sbom}" > /dev/null \
      || { echo "${sbom} doesn't list the imtype crate" >&2; exit 1; }
  done
done
ls -l out
