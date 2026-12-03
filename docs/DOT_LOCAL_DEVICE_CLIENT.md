# Dot local device client

The local device client is a foreground Python process. It does not install a
background service, run arbitrary commands, or accept remote keyboard text.
Each screenshot, selected-file read, preview, or optional one-step input still
requires confirmation on the local computer.

## Requirements

- Python 3.11 or newer.
- A Chat2API HTTPS origin with Dot local-device support enabled.
- Pillow for screenshots and previews: `python -m pip install pillow`.
- PyAutoGUI is optional and is needed only for locally approved click/navigation
  actions: `python -m pip install pyautogui`.

Run the script from the repository checkout:

```powershell
python scripts/dot_local_client.py --server https://chat2api.example.com --name "Office PC"
```

Enter the one-time pairing code from Dot settings. The client stores the device
ID and token for later runs. On Windows the token is protected with the current
Windows user's DPAPI credentials; on macOS/Linux the config file is stored with
owner-only permissions (directory `0700`, file `0600`). The credential file is
not synced by the client.

After pairing, the client can be started without repeating the server or name:

```powershell
python scripts/dot_local_client.py
```

The default Windows credential path is `%APPDATA%\Chat2API\Dot\local-device.bin`.
On macOS/Linux it is `~/.config/chat2api/dot-local-device.json`. Override it with
`--config` when a managed path is required.

## Re-pairing and revocation

- Use `--re-pair --server https://chat2api.example.com --name "Office PC"`
  to replace the local saved credential with a new pairing. Revoke the old
  device in Dot settings; replacing the local file does not revoke the old
  server-side device.
- Use `--forget` to remove only the local credential. This does not revoke the
  server-side device; revoke it in Dot settings as well.
- If authorization is revoked, expired or disabled, the client stops. Check
  the device state and policy in Dot settings before pairing again.

## Permission boundary

Every request is shown locally and requires typing `YES`. Reading a file
requires selecting one regular UTF-8 text file and separately approving the
share. Preview is capped at 10 FPS, 30 minutes and the server-side byte quota.
Agent-driven click/navigation additionally requires `--allow-input`, explicit
account/admin enablement, approval, a fresh screenshot hash and a second local
confirmation with a countdown. Text entry and arbitrary shell execution are
not supported.

The client uses HTTPS only and refuses redirects so its bearer token is not
forwarded to another origin. Do not share the credential file. If a computer
is lost, revoke its device immediately from Dot settings.
## Portable Windows x64 build

The Windows Actions workflow builds and uploads a portable console executable
after the DPAPI credential tests pass. From the successful
“P-01 Windows runtime lock regression” run, download the
`Chat2API-Dot-LocalClient-windows-x64` artifact. The executable is
`Chat2API-Dot-LocalClient.exe`; it does not need a separate Python installation.

To build it locally from a Windows checkout:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/build_dot_local_client.ps1
```

The executable runs in the foreground and does not install an auto-start
service. First run it with `--server` and `--name` to pair; later runs can
start it without those arguments. The saved token remains protected by DPAPI.
