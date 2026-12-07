# REGIS OS

> **An AI-native, cryptographically verified Debian 13 Linux desktop environment with explicit human review gates, dual-slot rollback, and persistent user state.**

[![Deploy GitHub Pages](https://github.com/Saatwik-ss/REGIS/actions/workflows/pages.yml/badge.svg)](https://github.com/Saatwik-ss/REGIS/actions/workflows/pages.yml)

**Website & Full Docs:** [saatwik-ss.github.io/REGIS](https://saatwik-ss.github.io/REGIS/) &middot; [Site Source](docs/index.html) &middot; [Attached Documentation](docs/docs.html)

---

## Editions & Downloads

REGIS is available in three options sharing the same immutable Debian 13 core, separate 24 GiB persistent user disk (`/home/regis`), RSA-3072 boot verification, and manual review engine:

| Edition | Download | Size | Contents |
|---|---|---|---|
| **Current Windows VM + Ollama Model** | [`REGIS-main.zip`](https://github.com/Saatwik-ss/REGIS/archive/refs/heads/main.zip) (`Start-REGIS.cmd`) | Source + VM controller | Current live Windows (`WSL2 + KVM + WSLg`) desktop launcher pairing host **Ollama `qwen3:4b`** over `org.regis.ollama` with bundled **Offline `Qwen3 0.6B`**. |
| **REGIS AI-Native OS (Portable Linux)** | [`regis-linux-ai.tar.gz`](https://github.com/Saatwik-ss/REGIS/releases/latest/download/regis-linux-ai.tar.gz) ([`.sig`](https://github.com/Saatwik-ss/REGIS/releases/latest/download/regis-linux-ai.tar.gz.sig)) | `1.78 GB` | Standalone portable AI-native Linux OS with bundled offline **Qwen3 0.6B** (`llama-server`), 17 live inspection topics, and human-reviewed execution. |
| **REGIS Bare-Bones Linux OS (Portable Linux)** | [`regis-linux-basic.tar.gz`](https://github.com/Saatwik-ss/REGIS/releases/latest/download/regis-linux-basic.tar.gz) ([`.sig`](https://github.com/Saatwik-ss/REGIS/releases/latest/download/regis-linux-basic.tar.gz.sig)) | `1.26 GB` | Minimal Debian 13 + `labwc`/`sway` Wayland Linux OS with zero bundled AI weights, persistent home/credentials, signed user Flatpaks, and manual review controls. |

Verify downloads against the repository signing key ([`docs/regis-public.pem`](docs/regis-public.pem), SHA-256 fingerprint `7f57e98f253e0d33a4fe0f9f08feaa188258be25899713939dd85ba9c3e2a635`).

---

## Key Capabilities

- **Dual AI Inference Architecture (AI-Native OS):** Run 100% locally inside the VM via `Offline · Qwen3 0.6B`, or pair with host Windows Ollama (`Qwen3 4B`) over an inference-only virtual serial bridge exposing no host files or host shell.
- **5-Class Governance & Audit Ledger:** Every state change is classified (`auto`, `ask`, `admin`) and logged to SQLite (`regis.gateway`). Nothing mutates without explicit per-step approval in **Changes**, and reversible actions support reviewed undo.
- **Disposably Isolated Command Sandbox:** Reviewed shell commands execute inside a fresh isolated namespace with an ephemeral workspace—no access to `/home/regis`, host mounts, session D-Bus, network, or `sudo`.
- **RSA-3072 Verified Dual-Slot Boot:** Full-disk signatures are checked prior to every KVM launch. System writes reset on reboot; two failed starts roll back automatically to the previous confirmed image without touching personal data.
- **Emergency Stop & Clean Recovery:** `regis stop` persists across reboots, invalidates pending approvals, and restores throttled scopes. Recovery mode opens an uncustomized Foot terminal and gates kernel/process/terminal repair behind password confirmation.
- **Call-Aware Resource Controls:** Wrap developer builds with `regis work run NAME COMMAND` so REGIS can lower CPU weight or pause noisy services only during active WebRTC REGIS Calls (`regis call`, `regis benchmark`).

---

## Quickstart

### Windows Default Installer (`WSL2 + KVM + WSLg` — Downloads Both Models)

Installs the REGIS VM launcher under `%USERPROFILE%\REGIS`, downloads & verifies `regis-linux-ai.tar.gz` (bundled **Offline `Qwen3 0.6B`**), installs/starts Ollama if needed, and pulls **`qwen3:4b`**:

```powershell
powershell -NoProfile -Command "irm https://raw.githubusercontent.com/Saatwik-ss/REGIS/main/scripts/install-windows.ps1 | iex"
```

Launch with **`Start-REGIS.cmd`** (pass **`--pull-models`** to pull `qwen3:4b` automatically, or confirm the interactive `[Y/n]` CLI prompt when `qwen3:4b` is absent):

- **First sign-in:** Create and confirm the local `regis` password inside the VM window (`Ctrl+Alt+G` releases pointer/keyboard capture).
- **Switch editions (`1` AI-Native / `2` Bare-Bones):** `Start-REGIS.cmd --choose-model`.
- **Offline AI only:** Run `Start-REGIS.cmd --no-ollama` to disconnect the host Ollama bridge and use built-in `Qwen3 0.6B` only.
- **Display & device options:** `--resolution 1440x900`, `--cpus 2`, `--microphone`.
- **Stop & WSL shutdown:** Run **`Stop-REGIS.cmd`** (or `python -m updates.windows --stop`; pass `--stop-ollama` to close Windows Ollama too) to power down the VM cleanly and run `wsl --shutdown`.
- **Backups:** Shut down the VM (`Stop-REGIS.cmd` or desktop power menu) and run **`Backup-REGIS.cmd`** to export a verified sparse archive and `SHA256SUMS` manifest to `%LOCALAPPDATA%\REGIS\Backups`.

### Portable Linux (`x86_64` — Default Installer Downloads Both Models)

Requirements: Python 3.11+, `curl`, OpenSSL, and QEMU (`x86_64`) with GTK, PulseAudio, and KVM support:

```sh
# Default AI-Native OS (downloads + verifies Offline Qwen3 0.6B archive and pulls Ollama qwen3:4b):
curl -fsSL https://raw.githubusercontent.com/Saatwik-ss/REGIS/main/scripts/install-linux.sh | sh

# Bare-Bones Linux OS (no AI models):
curl -fsSL https://raw.githubusercontent.com/Saatwik-ss/REGIS/main/scripts/install-linux.sh | sh -s -- --basic
```

---

## Desktop Controls (`labwc` & `sway`)

| Shortcut | Action |
|---|---|
| `Super+D` | Application launcher |
| `Super+Enter` | Open Foot terminal |
| `Super+A` | Open REGIS Assistant (`AI-Native` & `Offline`) |
| `Super+R` | Open Changes & Approval Review |
| `Super+E` | Open Mousepad text editor |
| `Super+I` | Open Desktop Settings |
| `Super+Shift+E` | Sign out, restart, or shut down VM |

See [docs/docs.html](docs/docs.html), [desktop/README.md](desktop/README.md), and [updates/README.md](updates/README.md) for full references.

---

## Build & Test From Source

Inside a Debian 13 `amd64` builder (or WSL2 `REGIS-Dev` with `mmdebstrap`, `syslinux`, `syslinux-common`, `mtools`, `dosfstools`, `e2fsprogs`, `fdisk`, `openssl`, and `qemu-system-x86`):

```sh
# 1. Build root filesystem (omit image/bundle for Bare-Bones OS)
sh image/bootstrap /opt/new-root
bash image/bundle /opt/new-root runtime.tar.gz qwen3-0.6b.gguf QWEN-LICENSE
bash image/pack /opt/new-root /opt/new-output labwc --test-home

# 2. Run host & gateway unit tests
python3 -m unittest discover -s tests -v

# 3. Smoke-test a signed image against a disposable home disk
python3 -m updates init "$trial/store" "$trial/public.pem"
openssl dgst -sha256 -sign "$trial/private.pem" -out "$trial/system.sig" /opt/new-output/system.img
python3 -m updates stage "$trial/store" /opt/new-output/system.img "$trial/system.sig"
python3 -m updates boot "$trial/store" /opt/new-output/home.img --smoke-test --kvm
```

Automated tests use disposable stores and test home disks (`--test-home`) and never touch personal home images. Physical bare-metal bootloader integration and Secure Boot enrollment remain separate release tasks outside the QEMU/KVM image.
