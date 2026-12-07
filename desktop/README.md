# REGIS desktop

The REGIS shell runs as the signed-in user. The panel opens application search, the local assistant and reviews of changes to this computer. The compositor manages windows and workspaces. Mako displays notifications. Ordinary apps and review work without a model.

## Start a session on Debian 13

Install these packages in the test system.

```sh
sudo apt install sway labwc foot mousepad dbus-user-session python3-gi \
    gir1.2-gtk-3.0 gir1.2-gtklayershell-0.1 gir1.2-libxfce4windowing-0.0 \
    libglib2.0-bin fonts-inter fonts-dejavu-core adwaita-icon-theme librsvg2-common mako-notifier
```

From the project directory on a text console, run `sh desktop/start sway` or `sh desktop/start labwc` as a regular user. Sway tiles ordinary windows. Labwc stacks them. Both use the REGIS shell and their own project configuration.

To offer REGIS on an existing graphical login screen, install the project at `/opt/regis` in the test system. Register the two entries with `sudo install -Dm644 -t /usr/share/wayland-sessions desktop/regis-labwc.desktop desktop/regis-sway.desktop`. Sign out and choose a REGIS session at the next login.

## Keyboard controls

| Keys | Action |
|---|---|
| Super+D | Search installed applications. Use Down to enter the list, Enter to launch or Escape to close. |
| Super+Enter | Open a terminal. |
| Super+E | Open the text editor. |
| Super+R | Open action review. |
| Super+A | Ask the local assistant. |
| Super+I | Open desktop settings. |
| Alt+Tab or Alt+Shift+Tab | Switch windows. |
| Super+1 through Super+4 | Switch workspaces. |
| Super+Shift+1 through Super+Shift+4 | Move the focused window to a workspace. |
| Super+F | Toggle full screen. |
| Alt+F4 | Close the focused window. |
| Super+Shift+R | Reopen the panel if it exits. |
| Super+Shift+E | Open sign-out, restart and shutdown controls. |

## Compare the two sessions

Install `wtype`, `wlrctl` and, for screenshots, `grim`. Run as a regular user. Each test starts a private session bus, home directory and headless Wayland display.

```sh
python3 desktop/check_session.py sway
python3 desktop/check_session.py labwc
```

Add `--screenshot PATH.png` to save the review screen to a new file. The checks exercise panel readiness, the terminal, the launcher, keyboard focus, workspace switching and return to the terminal after closing review.

Repeat on the reference laptop with a live video call to verify actual keyboard focus, two-way audio and video. Also test accessibility, display scaling and sign-in. The current shell targets a single display.
