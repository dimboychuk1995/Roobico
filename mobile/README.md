# Roobico mobile app

One Expo / React Native app for iOS and Android. Plan and status:
[PLAN.md](PLAN.md). Project rules: [../CLAUDE.md](../CLAUDE.md).

## Preview: see the app while you code

One page with the live app in phone and tablet frames, in the light and the
dark theme. No phone and no QR code needed.

### First time

1. Install the dependencies:
   ```powershell
   cd mobile
   npm install
   ```
2. The repository root must have a Python venv (`venv` or `.venv`) and a `.env`
   that points to the dev database (port 27017).

### Every day

1. Start it from the `mobile` folder:
   ```powershell
   npm run preview
   ```
   The command starts the Roobico server and Expo for you. If they already run,
   it uses the running ones.
2. Wait for "Preview is ready" and open `http://localhost:7777`:
   - **in VS Code**: `Ctrl+Shift+P` → `Simple Browser: Show` → paste the address.
     You can drag the tab to the right, next to the code;
   - **in Chrome**: just open the address.
3. Sign in in any window and the others sign in too. Use the test account (see
   below why). After a restart of the preview you need to sign in again.
4. Edit the code in `src/` and save. The windows update by themselves in a few
   seconds and stay on the same screen.
5. To stop, press `Ctrl+C` in the terminal. Only what the command itself
   started is stopped.

The first load after a start can take a couple of minutes, because Expo builds
the app. After that it is fast.

### What is on the page

| Control | What it does |
|---|---|
| Screen | opens the chosen screen in all windows |
| Zoom | "Fit to height" or an exact percentage |
| Reload | reloads the windows, each one stays on its screen |
| Switch account | signs out in all windows |
| Light / Dark next to a device name | shows or hides that window |
| Show all | brings back every hidden window |
| Show in all (above a window) | opens this window's screen in the others. Handy for a work order or a customer, which are not in the Screen list |
| Hide (above a window) | hides this window |

The devices are iPhone (402×874), Android phone (412×915), iPad (820×1180) and
Android tablet (800×1280), in portrait.

**Hide the windows you do not need.** Each window is a full copy of the app, so
fewer windows load faster. A hidden window is switched off completely: text
typed into it is lost, but it comes back on the same screen. Your choice is
remembered the next time you open the page.

To see the app as a mechanic, press Switch account and sign in as a mechanic.
All windows switch to that user. The Log out button inside the app does not work
here: it asks for confirmation in a system dialog, which a browser does not have.

### Careful: the data is real

The dev database is a nightly copy of production with real customers. The
preview does not touch production, but **emails and push notifications sent from
it can reach real people**. Do not send invoices or estimates to customers that
are not yours to test with; work in the test tenant. Everything created during
the day is erased at night.

If `.env` points to production (port 27018), the preview refuses to start. But
if you started the server on port 5000 yourself, the preview uses it as it is
and does not check which database it works with.

### What the preview cannot show

A browser draws all the windows, so check these on a real device before a
release:

- the camera, VIN and plate scanning, photo and file uploads;
- push notifications;
- system confirmation dialogs (`Alert.alert`). They do not appear in a browser,
  so, for example, a delete that asks for confirmation does nothing;
- the keyboard, gestures, screen rotation and system fonts.

The windows differ only in screen size. Code under `Platform.OS === "ios"` or
`"android"` does not run in any of them.

### If something is wrong

| What you see | What to do |
|---|---|
| "Port 7777 is in use" | the preview is already running, open the address. Another port: `$env:PREVIEW_PORT=7778; npm run preview` |
| "Port 5000 is in use, but /healthz does not answer" | another program uses the port, or the server cannot reach the database. Close it or set `PREVIEW_FLASK_PORT` |
| "Port 8081 is used by another program" | close it or set `PREVIEW_METRO_PORT` |
| "Dependencies are not installed" | run `npm install` in `mobile` |
| "Python not found" | create a venv in the repository root |
| "Roobico server is not answering" in a window | the server has crashed, see the `[server]` lines in the terminal |
| "Failed to compile" in a window | an error in the code; the file and line are on the screen |
| Edits do not show up | press Reload. If that does not help, `Ctrl+C` and start again |
| A window you need is missing | it is hidden, press Show all |
| "Too many login attempts" | more than 10 sign-ins in 5 minutes, wait a little |

### How it works

`scripts/preview/`:

- `start.mjs` starts the server, Expo and the proxy;
- `proxy.mjs` gives them one address: requests with `/api/` go to Flask,
  everything else goes to Expo. The proxy keeps the session cookie, not the
  browser. Otherwise the login would not hold inside VS Code and would mix with
  the web version on `localhost:5000`. The proxy is reachable only from this
  computer;
- `frame.js` is inserted into the app pages: server address and window theme;
- `shell.html` is the page with the windows. Add a new screen that needs no
  parameters to its Screen list, and a new device to `DEVICES`.

The app code knows nothing about the preview, and the preview never gets into an
app build. Proxy tests: `npm run test:preview`.

## On a real device

```powershell
npx expo start
```

Scan the QR code in Expo Go. By default the app talks to
`https://app.roobico.com`, **which is production**. To use a local server, run
`python run.py` in the repository root, then on the login screen tap `Server:`
and enter `http://<computer IP>:5000`. The device and the computer must be on the
same Wi-Fi network.

## TestFlight build

```powershell
npx eas-cli build --platform ios --profile production --auto-submit
```

The command asks for Expo and Apple logins, so run it yourself in a terminal.
