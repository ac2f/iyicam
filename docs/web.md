# iyiCAM in a browser (`iyicam serve`)

The web app is the desktop program's interface (menus, tool bars, docks, the drawing) in a browser, and **the browser does
all the CAM work**: iyiCAM's own Python package runs inside the page, in a Web Worker, with [Pyodide](https://pyodide.org)
(numpy and pyclipper from Pyodide, ezdxf and svgelements from PyPI). It gives the same toolpaths and the same G-code text as
the desktop program (about half the speed). Nothing of a drawing is calculated on a server.

```
 browser (Chrome, Edge, Firefox, Safari: phone or desktop)
   page + engine (Pyodide in a Web Worker: iyicam.service.ops)         <- the CAM
        |  /app/..., /api/...
 iyicam serve   (static app, iyicam.zip, key, files API)               <- no CAM
        ^  the agent connects OUT (long poll), so it works behind NAT
 iyicam agent   (list / read / write files inside its roots)           <- no CAM
```

* **`iyicam serve`** serves the app (`iyicam/webapp/`) at `/app/`, the Python package for the worker (`/app/py/iyicam.zip`,
  built from the installed package without `gui`, `web`, `webapp`, `share`), signs people in with the **key** and passes file
  requests between the browser and the agent. With `--local` it shares folders of its own computer instead
  (`--root DIR`, repeatable).
* **`iyicam agent`** runs on the workshop PC and shares the folders it is given. Several browsers may use one agent.
* Without an agent and without `--local` the app still works: it opens and saves files of the device itself (file picker,
  download). When the server shares files but its agent is not connected, Open and Save say so ("Workshop PC (not
  connected)") instead of going to the device without a word; pressing it asks the server again, so an agent that has
  just connected is used at once.
* On an iPhone or iPad the file picker is given no list of kinds: iOS greys out every file whose extension it does not
  know (`.cdr`, `.plt`, `.icam`, `.nc` ...) when one is given. The file chosen is checked afterwards, and one the app does
  not open is refused with a message.

```bash
python -m pip install -e .                                    # no Qt needed for serve / agent
iyicam serve --local --root ~/jobs                            # one computer: http://localhost:8300/app/
iyicam serve --show-key                                       # the key to type in the page

iyicam serve --host 0.0.0.0                                   # a server (put HTTPS in front of it: --trust-proxy)
iyicam agent --server https://iyicam.example.com --key ABCDEF-... --root ~/jobs    # on the workshop PC
```

Options: `serve [--host --port --local --root DIR ... --pyodide DIR --show-key --new-key --trust-proxy --max-file-mb --quiet]`,
`agent --server URL --key KEY [--root DIR ...] [--exclude NAME|PATH ...] [--name --max-file-mb --no-index --quiet]` or
`agent --settings` (the key can also be in `IYICAM_KEY`).
On Windows: `packaging\web_windows.bat [--local --root D:\Jobs]` starts the server, `packaging\agent_windows.bat -ServerUrl URL
-ServerKey KEY -Root D:\Jobs` keeps the settings of the agent and runs it in the background (`-Stop`, `-Restart`; its log is
`%USERPROFILE%\.iyicam\agent.log`).
### Finding files on the workshop PC

The file browser of the web app (Open, Import, Save to the workshop PC) shows each folder with its name, kind, date and size.
A click on a column sorts by it (again: the other way round); folders come first and are sorted the same way; the order is
remembered on the device. What is typed in the search box filters the folder at once; **Enter** (or the magnifier) looks in
every folder below it (from the top: in every shared folder), and the results show where each one is. Several words must
all be in the name, in any order and any case (`iyi kesim` finds `İYİ KESİM.nc`); `*` and `?` make a pattern (`*.plt`,
`kap?-*`). The kind list keeps only projects, drawings, images, G-code or one extension, in the folder and in a search.
Escape in the search box goes back to the folder. The agent does the searching (at most 500 results and 10 seconds; what is
left out of the shared folders is never searched); an agent too old to search is answered from the listings it sent ahead.

### Settings, shared and left-out folders, services (Edit > Server and Agent)

The window keeps the settings of both in `~/.iyicam/share.json`; `agent --settings` and `serve --settings` take everything
from there (`agent.json` beside it belongs to another program and is not read).

* **Shared folders** (allowed): only these are reached; none given means the home folder.
* **Left out** (not shared, not watched): a folder by its full path (`D:\Jobs\old`), a name anywhere (`node_modules`,
  `$RECYCLE.BIN`, `*.bak`, `Old*`; case and Turkish letters do not matter) or a path below a shared folder (`Archive/2019`).
  What is left out is not listed, read or written, and its changes are not followed. System, program, recycle-bin and
  cache folders are on the list to start with (`Defaults` adds them again); `--exclude` gives more on the command line.
* **Listings sent ahead**: the agent sends the server the listings of the shared folders (names, sizes, dates; never what
  is in a file), so a folder opens at once instead of after a round trip to the workshop. It does not crawl the disk: it
  knows the roots and two levels below them, every folder a browser opened and the folders inside it. An open folder is
  listed again every 2 s; any other known folder only has its own date looked at every 20 s. A change that does not show
  in the listing (a temporary file of a program, a kind of file the app does not open, a left-out folder) sends nothing.
  At most 20 000 folders are known (the least used are forgotten); the server keeps the listings in memory only, and an
  older agent or server simply asks every time (`--no-index` turns it off).
* **Running** (at the top of each tab): whether the agent runs and how (a service, or a background process and its
  number), and whether it is connected to the server, since when, or why not (the server cannot be reached, it does not
  take the key, the settings are missing). The running agent or server writes this to `~/.iyicam/agent.status.json`
  (`server.status.json`); the agent asks the server at once whether it takes the key, so *Connected* shows within a
  second instead of after the first long poll. The status bar of the main window shows the same (*Agent: Connected*);
  clicking it opens this window. *Start* saves the settings and starts it (the service when one is installed, otherwise
  in the background until sign-out); *Stop*, *Restart* and *Log* do what they say.
* **Start when I sign in to Windows**: no administrator needed. An entry in
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` (on Linux a file in `~/.config/autostart`) runs
  `iyiCAM.exe service-run agent --home <user folder>`, the program without a console window, so nothing opens. It runs
  while the person is signed in; a service runs before anyone signs in.
* **Services**: *Install Service* makes the agent or the server start with the computer, before anyone signs in, and
  again after a fault (Windows asks for an administrator). The packaged program (`dist\iyiCAM` too) runs
  `iyicam-cli.exe service-run agent|server --home <user folder>`; on Linux it is a systemd unit (`iyicam-agent`,
  `iyicam-server`; `sudo iyicam service install agent`). A running service reads `share.json` again when it is saved,
  so changing a setting needs no administrator. Without a service *Start* runs it in the background, until sign-out. A service
  runs as LocalSystem on Windows: a network drive mapped to a letter (`Z:`) is not seen; give it as `\\server\folder`.

```bash
iyicam service install agent        # or: remove | start | stop | restart | status   (agent | server)
iyicam agent --settings             # what the service runs, by hand
```

`--pyodide DIR` serves a Pyodide 0.27.7 "full" folder (and the wheels of ezdxf, svgelements, pyparsing, typing_extensions,
fonttools put beside it) instead of the jsDelivr CDN and PyPI, for a workshop without internet.

**Security.** One key (24 letters and digits, `~/.iyicam/server.key`; `--new-key` replaces it and signs everybody out).
A browser signs in with it and gets a cookie (`HttpOnly`, `SameSite=Strict`); after ten wrong keys an address waits.
The agent uses the same key as a bearer token, so over the internet use HTTPS (the agent warns about plain HTTP). Files are
reached only through the roots: virtual paths (`jobs/a.icam`), no `..`, no hidden names, no link that leads out, only the kinds
of file the app uses are read, programs and scripts are never written, 64 MB at most. The pages are cross-origin isolated
(COOP/COEP) with a CSP; the server does no CAM and keeps no file.

Details: the HTTP API, the agent protocol, cancelling, loading time and the self-hosted Pyodide are in
[webapp/server.md](webapp/server.md); the interface in [webapp/](webapp/) (`CONTRACT.md`). The operations the engine
answers are those of [service.md](service.md).
