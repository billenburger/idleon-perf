# Security and privacy

idleon-perf is a third-party tool that reaches into a running game, so here is everything it
does on your PC, the one real risk, and how to check that the download is what it says.

## What it does

- It's plain Python and JavaScript, about 2,100 lines, with no dependencies outside Python's
  standard library and no compiled files. You can read all of it in the `idleon_perf` folder.
- It runs as you. It doesn't need admin rights and installs nothing.
- To find the game it reads Steam's install path from the registry and Steam's
  `libraryfolders.vdf`. To check which program owns the debugging port it runs Windows' own
  `netstat` and `tasklist`.
- It starts `LegendsOfIdleon.exe` with Chromium's debugging port open on 127.0.0.1 and patches
  the running game through it. Nothing on disk changes: close the game and it's stock again.
- It writes only to the `idleon-perf-logs` folder: memory samples and crash reports (the map and
  menu you were on, actor counts, memory figures). No account names and no save data.

## What it doesn't do

- **It never connects to the internet.** Every connection it makes goes to 127.0.0.1. The
  connection code refuses any other address, and a test fails the build if an address outside
  this PC appears in the code.
- **It doesn't touch your save, your account or your login.** The patches change how the game
  draws and how fast some of its lookups run, not what they return. The summoning patches
  re-check a sample of their answers against the game's own code and switch themselves off at
  the first disagreement.
- **It only connects to Idleon.** Before patching, it checks that the program listening on the
  port is `LegendsOfIdleon.exe`, and it checks again after starting the game. If it's a browser
  or anything else, it stops.
- It doesn't download or update anything.

## The one real risk: the debugging port

While the game runs with the debugging port open, **any program on your PC can control the game
page through it**, including reading your login session. That lasts until you close the game,
even if you've already closed idleon-perf.

The port only listens on 127.0.0.1, so nothing outside your PC can reach it. But every program
on your PC can, and that includes other Windows users' programs if you share the PC. So:

- don't run idleon-perf next to software you don't trust,
- on a shared PC, close the game when you're done,
- and when you don't need the patches, just launch the game from Steam as usual. That starts it
  without the port.

A program that's already running on your PC as you could do plenty of damage without the port,
so the port mostly matters on shared PCs and alongside software you don't fully trust.

## Checking a download

Releases are built and uploaded by GitHub Actions from the tagged source
(`.github/workflows/release.yml`), never on anyone's PC. Each release has:

- `SHA256SUMS.txt`. In PowerShell, `(Get-FileHash .\idleon-perf-X.Y.Z.zip).Hash` should match
  the line for that zip.
- A signed build provenance attestation. With the [GitHub CLI](https://cli.github.com/),
  `gh attestation verify .\idleon-perf-X.Y.Z.zip --repo <this repo>` checks that the zip came
  from that workflow run.

Only download idleon-perf from this repository's Releases page. Anyone re-uploading it
somewhere else could have changed it.

## Reporting a problem

Open an issue. For a security problem, describe it in general terms there without the details
anyone could misuse, and I'll follow up.
