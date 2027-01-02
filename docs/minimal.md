# A minimal offline install

One Raspberry Pi by the turntable, and nothing else. It hears what you play and names it from your own fingerprints.
You catalogue records from photos you take, typing in what's on them. Nothing streams and nothing is archived. Once
it's installed, no component talks to anything outside the Pi.

## What runs

| Component | What it does here |
|---|---|
| capture | config only, no service: it holds the input's settings (`[capture] device`, the sample rate) and the level test. With no MP3 encoder (`[capture] encode = false`: there's no stream to feed) and no session tap (`[capture] tap = false`: there are no listening sessions), nothing would read it, so setup doesn't install or start it |
| identifier | opens the sound card itself (`[identifier] audio = "device"`: ffmpeg on `[capture] device`, not through capture) and looks each song up in your prints. No recognizer |
| prints | the fingerprint store: every play you've named, which the identifier looks songs up in |
| catalog | your records. No online sources (`lookups = []`, `artwork = []`): details are what you type, covers are your photos |
| web-api | the event log and now playing, which every other component talks to |
| intake | your photos of records. `reader.kind = "manual"`: you read the label and type it, so no vision model |
| console | the private admin page on your LAN: Intake, Review, Library, Components |

The panel (the touch screen) is optional: set `"component:panel" = true` if you have one. What doesn't run: stream,
public, publisher, hls, relay (no stream), recorder, archive, sessions (no archiving), outputs, ha, mqtt (nothing sent
anywhere). That leaves six services (identifier, prints, catalog, web-api, intake, console); the console's
Components page shows the five besides itself (`[console] components`, which setup writes).

## The answers file

[`examples/minimal-offline.answers.toml`](../examples/minimal-offline.answers.toml) answers every question that makes
this install, so nothing needs editing by hand afterwards:

```sh
./setup.sh --answers examples/minimal-offline.answers.toml
```

It also answers what has an obvious answer here: no apt (install the packages first, below), no capture encoder or
session tap (so no capture service), prints backups in
`<data>/prints/backup`, Olaf built in `<data>/olaf` (`{data}` in an answer is the data
directory; the input's sample rate is the card's, read from it), and a console that answers this machine and private networks (`loopback`, `private`). Party requests
aren't asked at all without public.

Setup then asks only what only you know: the site's name and time zone, which input is the turntable (and whether to
share it through `/etc/asound.conf`), whether to run the level test, and a passphrase for the console (12 characters or
more; Enter for none: the admin token works too). [`examples/minimal-offline.needlestack.toml`](../examples/minimal-offline.needlestack.toml)
shows what it writes. Tests check that the two files still agree and that setup asks nothing else.

Without the file, answer no to the stream and to public on a single machine: capture then defaults to no encoder
and no session tap (so it runs no service), and the identifier to the input itself. The rest (no record sources, intake on, the others off) you answer yourself.

## Installing without the internet

Setup reaches out in three places: apt (system packages), pip (Python packages) and git (Olaf, the print engine,
from GitHub). Each can use a local copy instead. Collect the copies on a machine that's online, put them on a USB
stick, and install on the Pi with `--offline`.

**1. System packages.** Install these on the Pi while it's still online, or from a local apt mirror:

```sh
sudo apt-get install python3 python3-venv git alsa-utils ffmpeg make gcc python3-dev
```

Python has to be 3.11 or newer. With `--offline`, setup doesn't offer apt by default; `setup.sh` stops and lists what's
missing.

**2. Python packages: a wheelhouse.** On a connected machine, download the wheels for the Pi's Python and
architecture. `python3 -V` on the Pi gives its version (3.13 below):

```sh
pip download -d wheels --only-binary=:all: --implementation cp --python-version 3.13 \
  --platform manylinux_2_28_aarch64 --platform manylinux2014_aarch64 \
  "jsonschema>=4.18" "referencing>=0.30" "tomlkit>=0.12" "numpy>=1.26" "cffi>=1.16" "pillow>=10" "setuptools>=68" wheel
```

That covers Needlestack, its `identifier` and `intake` extras, and what building Needlestack and Olaf's binding needs
(`setuptools`, `cffi`). Add `pyserial>=3.5` for the panel. On the Pi itself, or another machine of the same kind, drop
the `--only-binary`, `--implementation`, `--python-version` and `--platform` options.

**3. Olaf.** A copy of its repository that has the pinned commit:

```sh
git clone https://github.com/JorenSix/Olaf.git Olaf
```

Setup builds the pinned commit from it: `f6f7cbefb50485953f71100c9d08c625f01780ba` (`OLAF_COMMIT` in
`needlestack.identifier.olaf_build`). After the checkout it checks that `git rev-parse HEAD` is exactly that commit
and builds nothing otherwise.

**4. On the Pi,** with the stick at `/media/usb` and Needlestack's repository copied across:

```sh
./setup.sh --offline --wheels /media/usb/wheels --olaf-src /media/usb/Olaf --answers examples/minimal-offline.answers.toml
```

- `--wheels DIR` (or `NEEDLESTACK_WHEELS`): every pip install uses `--no-index --find-links DIR`, including
  Needlestack itself, the components' extras and Olaf's build.
- `--olaf-src DIR` (or `NEEDLESTACK_OLAF_SRC`): Olaf is cloned from that copy into `<data>/src/Olaf`, not from
  GitHub. A clone already in `<data>/src/Olaf` is used as it is.
- `--offline` (or `NEEDLESTACK_SETUP_OFFLINE=1`): no check that calls out runs, nothing is fetched, and apt isn't
  offered by default. pip never goes to PyPI: every pip install gets `--no-index`. Without `--wheels` there is
  nothing to install from, so setup stops before asking anything unless what it needs is installed already.

By hand, the build is `python -m needlestack.identifier.olaf_build --from /media/usb/Olaf --wheels /media/usb/wheels
--offline --out ~/.local/share/needlestack/olaf`.

## Your first record

1. **Photograph it.** On the console's **Intake** page (`http://<pi>:8090/intake`), take a photo of the label or the
   sleeve ([intake.md](intake.md)).
2. **Type what it is.** The manual reader reads nothing, so each photo is one item: type the artist and title (for
   a single, each side's song), and the label and catalog number if you like, then **file** it. With no online
   sources it's added as you typed it, and your photo becomes its cover.
3. **Play it.** The first time, the identifier doesn't know the side. The play waits in **Review**. Answer it there
   with the record and side, once.
4. **From then on your prints name it.** The next time you play that side, the identifier knows it within seconds,
   from your own prints, without asking anything outside the Pi. It names songs as far as the record lists them: a
   single's, or an LP's once it has a tracklist.

To skip the Review step, say what you're putting on before you drop the needle: `needlestack announce RECORD_ID
--side A` labels the current or next play ([api.md](api.md)).
