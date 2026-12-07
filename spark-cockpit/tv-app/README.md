# Spark cockpit TV

A Windows desktop viewer for the cockpit's `/tv` page. Configure both cockpit addresses in `config.json` to open **Blue Zone** on the left and **DGX Spark** on the right. Each window has standard minimize, maximize, restore and close controls. Drag the edges to resize or use Windows Snap (`Win+Left` and `Win+Right`). Half-screen windows automatically use a compact, no-scroll layout with resource share, top workloads and one-hour history on screen.

```powershell
npm.cmd install
Copy-Item config.example.json config.json # then fill in the cockpit addresses
npm.cmd start
```

Run `npm.cmd start` again to reopen a closed window and return the pair to their half-screen positions. Start or reopen just one with `npm.cmd start -- --target=dgx-spark` or `npm.cmd start -- --target=blue-zone`.

| Option | Meaning |
|---|---|
| `url` / `COCKPIT_URL` | DGX Spark cockpit address, without `/tv`. |
| `blueZoneUrl` / `BLUE_ZONE_COCKPIT_URL` | Blue Zone cockpit address, without `/tv`. Omit it to start with just DGX Spark. |
| `--target=` / `--url=` | Open one target. Use `--url=` to override its cockpit address. |
| `--style=` / `style` | `terminal` (default), `daylight`, `control` |
| `--display=` / `display` | Display number, or `largest` (default: the biggest screen, normally the TV) |
| `--canvas=` / `canvas` | Wide layout reference width in CSS pixels (default 2240). |
| `--kiosk` | Start one target fullscreen for a dedicated TV. |
| `--presentation` | Show larger CPU, GPU and RAM readings, top work and one-hour charts. Press `P` or use the window's **Presentation** / **Dashboard** button to switch views. |

Host names belong in the environment or the git-ignored `config.json`. Each address needs a running cockpit server. When a feed is unavailable, its window waits and retries independently.

Keys are `F5` to reload, `F11` to toggle fullscreen, and `Ctrl+Q` to quit. The viewer uses the checked-out dashboard files with the configured servers' live data and keeps the display awake while it runs.

**Is it lighter than a browser?** No. Electron ships its own Chromium: about 330 MB on disk and about 490 MB of memory in four processes while showing the 4K page (measured). If you only want "no browser chrome", Edge's kiosk mode needs no install: run `start-edge-kiosk.cmd`.

Test without taking over the screen: `npm run shot` writes `tv.png` and quits.

Start at login (Windows): `powershell -ExecutionPolicy Bypass -File .\install-autostart.ps1`.

If PowerShell says running scripts is disabled, that is its execution policy: use `npm.cmd` instead of `npm`, and the `-ExecutionPolicy Bypass` form above, which applies to that one command only.
