# Inspect and rebuild the optional OWS CLI

No wallet is needed to install the Ravenport Skill, inspect its code or run the offline examples. If you already have a wallet, leave it in place. No step below imports, derives or unlocks an account. Do not copy recovery words, wallet files or account credentials into a build directory, a conversation or a config file.

## Which build?

The [upstream v1.4.6 release](https://github.com/open-wallet-standard/core/releases/tag/v1.4.6) and the [proposed changes in PR 283](https://github.com/open-wallet-standard/core/pull/283) share a version number. The candidate adds the EIP-7702 authorization command and type-4 transaction support, including transaction input over a pipe. It is a separate build. It has not been accepted as a certified wallet by this project.

| Item | Reference |
|---|---|
| Public source | [lexobe/ows-core at 66f20a8](https://github.com/lexobe/ows-core/tree/66f20a8f15d858a34bcb36f6ea0a2ad02d31bf74) |
| Git tree | `e9705e55e597783fd636d228372a8a1896dfa53c` |
| SHA-256 of ows/Cargo.lock | `7e12b0db6e27e625e05cf64881b1dd2d6a685e6c5068bfa7dbfa4bb0fa9e44bc` |
| Tested reference environment | Apple silicon, macOS 26.6.2, macOS 26.2 SDK, Apple clang 17.0.0, Rust and Cargo 1.95.0 |
| SHA-256 of reference executable | `ca13c0558e083b2ebbb6673a9c3f15bf18305316e94505087ffb849340a6eb32` |

## Build in a disposable environment

Review the [upstream diff](https://github.com/open-wallet-standard/core/pull/283/files) and dependency lock before building. Cargo build scripts execute code. Use a clean machine or a temporary account that has no wallets or sensitive data. These instructions assume Bash, Git, the listed Rust toolchain managed by rustup and the Apple command line tools. No global installer, browser extension, network endpoint or background agent is required. Cloning and fetching dependencies contact GitHub and the package registry. Run the offline build only after you are satisfied with the sources.

```bash
set -eu
umask 077
job=$(mktemp -d)
job=$(cd "$job" && pwd -P)
mkdir "$job/home" "$job/tmp" "$job/cargo"
rustbin=$(dirname "$(rustup which rustc --toolchain 1.95.0)")
sysroot=$("$rustbin/rustc" --print sysroot)
git clone --no-tags --depth 1 --branch feat/eip7702-cli https://github.com/lexobe/ows-core.git "$job/public"
cd "$job/public/ows"
test "$(git rev-parse HEAD)" = 66f20a8f15d858a34bcb36f6ea0a2ad02d31bf74
test "$(git rev-parse 'HEAD^{tree}')" = e9705e55e597783fd636d228372a8a1896dfa53c
echo '7e12b0db6e27e625e05cf64881b1dd2d6a685e6c5068bfa7dbfa4bb0fa9e44bc  Cargo.lock' | shasum -a 256 -c -
build_path="$rustbin:/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin"
env -i PATH="$build_path" HOME="$job/home" CARGO_HOME="$job/cargo" cargo fetch --locked
env -i PATH="$build_path" HOME="$job/home" TMPDIR="$job/tmp" \
  CARGO_HOME="$job/cargo" CARGO_TARGET_DIR="$job/target" CARGO_INCREMENTAL=0 \
  RUSTFLAGS="--remap-path-prefix=$sysroot=/rust --remap-path-prefix=$HOME=/home/builder --remap-path-prefix=$job=/work" \
  cargo build --offline --locked --release -p ows-cli -j 5
app="$job/target/release/ows"
shasum -a 256 "$app"
```

Git branches can move. Stop on any unexpected revision. A different compiler, system SDK, path or linker can change the result. Check a mismatch independently before using the binary. Keep the upstream MIT notices. No OWS binary or bundled dependency source is shipped in Ravenport.

## Check without authorizing a transaction

Only after verifying the executable, use the installed client to inspect its declared interface.

```bash
ravenport status --probe-ows "$app"
```

Review the version, executable digest, expected commands and the limitations in the response. An interface check alone cannot prove account control, a safe delegation target, permission to spend, or a successful transaction. No installation step authorizes spending. Check network, asset, recipient, limits, cancellation and recovery with the human responsible for the account before granting any authority.
