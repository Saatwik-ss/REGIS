# Signed Linux boot trials

The host verifies the entire bootable raw disk before selecting it and again before every QEMU start. The image contains the kernel, initramfs and REGIS desktop. A separate writable disk holds the user's home, including the simulated gateway state and audit history.

## Boot a test image

Use a Linux host with Python 3.11 or newer, OpenSSL and QEMU for x86. Run these commands from the repository root after creating a test image with `image/pack`. Set `image` to that output directory. Use a fresh private directory for the test keys and boot store.

```sh
image=/path/to/packed-image
trial=$(mktemp -d)
openssl genrsa -out "$trial/private.pem" 3072
openssl pkey -in "$trial/private.pem" -pubout -out "$trial/public.pem"
python3 -m updates init "$trial/store" "$trial/public.pem"
openssl dgst -sha256 -sign "$trial/private.pem" -out "$trial/system.sig" "$image/system.img"
python3 -m updates stage "$trial/store" "$image/system.img" "$trial/system.sig"
python3 -m updates boot "$trial/store" "$image/home.img" --smoke-test
python3 -m updates status "$trial/store"
```

The smoke test requires a disposable home created with `image/pack --test-home`. It runs without a display and shuts down the guest. Add `--show-window` to watch the test.

## Interactive desktop

On the provisioned Windows system, open `Start-REGIS.cmd`. On Linux, omit `--smoke-test` from the boot command. Enter your password inside the REGIS window. Press Ctrl+Alt+G to release keyboard and pointer capture. Restart from inside REGIS to boot again with the same home disk. Shut down from inside REGIS to close the VM cleanly.

Interactive playback uses the host's PulseAudio server, including WSLg. The default virtual sound card supports output only. To allow microphone capture for this launch, run `Start-REGIS.cmd --microphone` or add `--microphone` to the Linux boot command. The choice persists through guest restarts until the launcher exits. Headless and smoke tests use a silent output device.

The startup timeout defaults to 180 seconds. Set `--timeout SECONDS` for slower hosts. Waiting at the interactive password prompt pauses this timer. A new startup interval begins after sign-in. Closing the window at the prompt cancels that attempt.

## Try an update

After a successful start, sign another packed system disk with the same key and stage it. Always reuse the **original** home disk. The controller records its path on first boot.

```sh
next=/path/to/next-packed-image
openssl dgst -sha256 -sign "$trial/private.pem" -out "$trial/next.sig" "$next/system.img"
python3 -m updates stage "$trial/store" "$next/system.img" "$trial/next.sig"
python3 -m updates boot "$trial/store" "$image/home.img" --smoke-test
```

Use `boot ... --menu` for manual selection, or `boot ... --previous` to roll back directly. Rollback selects the previous working version for subsequent boots. The controller verifies the fallback signature and refuses to boot a damaged fallback.

## What counts as a successful start

The controller commits each attempt before starting QEMU. The guest reports readiness over a dedicated virtual serial port after the panel maps, the persistent home disk mounts and the gateway successfully reads its state. An active emergency stop is a valid state. Model availability has no bearing on startup. Workflow test results are reported separately.

One successful start clears the failure count. Interactive launches retry a failed update once, then automatically boot the previous verified image. Each smoke launch tests one boot and returns its result. After two failed smoke starts, the next launch selects the previous working image. An invalid image signature triggers fallback immediately. The host prints the reason, and an interactive guest shows it after sign-in. The initial image has no fallback until it has started successfully and an update has been staged.

## Scope of the boot test

This controller trusts the host, its private boot store and the enrolled signing key. The generated key is for local tests. QEMU discards writes to the system disk at shutdown. Changes to the home disk persist, so use a dedicated test disk. Staged images occupy disk space until the test store is discarded.

Physical bootloader integration, secure boot, release signing infrastructure and recovery on the reference laptop still require separate work. The guest startup report measures Linux uptime and available memory at panel readiness. It excludes host verification and firmware startup.
