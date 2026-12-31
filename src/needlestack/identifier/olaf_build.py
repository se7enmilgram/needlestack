"""Build Olaf for the identifier (decision 103): its C core (libolaf.so) and the CFFI binding (olaf_cffi), pinned.

Olaf (https://github.com/JorenSix/Olaf, AGPL-3.0 like Needlestack) is fetched and built on the machine the identifier
runs on; nothing of it is in this repository. The commit is pinned: a different commit or extraction setting can make
prints incompatible with the fingerprint store's (it refuses another engine version), so changing OLAF_COMMIT means
fingerprinting every play again.

    python -m needlestack.identifier.olaf_build [--out DIR] [--src DIR]

`needlestack setup` offers to run it when [identifier] olaf_dir holds no build (identifier/setup_checks.py).
Needs git, make, a C compiler and Python's headers (Debian: git make gcc python3-dev)."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

OLAF_REPO = "https://github.com/JorenSix/Olaf.git"
OLAF_COMMIT = "f6f7cbe"
TOOLS = {"git": "git", "make": "make", "gcc": "gcc"}           # command -> Debian package
RPATH_FROM = "extra_link_args=[f'-Wl,-rpath,{bin_dir}']"
RPATH_TO = "extra_link_args=['-Wl,-rpath,$ORIGIN']"


class BuildFailed(Exception):
    pass


def missing(which=shutil.which, include=None):
    """Debian packages the build still needs."""
    out = sorted({pkg for cmd, pkg in TOOLS.items() if not which(cmd)})
    if not (Path(include or sysconfig.get_paths()["include"]) / "Python.h").is_file():
        out.append("python3-dev")
    return out


def built(out, commit=OLAF_COMMIT):
    """True when `out` already holds this commit's library and binding."""
    out = Path(out)
    return ((out / "COMMIT").is_file() and (out / "COMMIT").read_text().strip() == commit
            and (out / "libolaf.so").is_file() and any(out.glob("olaf_cffi*.so")))


def _run(cmd, cwd=None, env=None):
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if r.returncode:
        raise BuildFailed(f"{' '.join(map(str, cmd))} failed: {(r.stderr or r.stdout).strip()[-400:]}")
    return r.stdout


def build(out, src, python=sys.executable, run=_run, log=print, commit=OLAF_COMMIT):
    """Fetch the pinned commit into `src`, build it, copy libolaf.so + olaf_cffi*.so + COMMIT into `out`."""

    out, src = Path(out), Path(src)
    if not (src / ".git").is_dir():
        log(f"fetching Olaf into {src}")
        src.parent.mkdir(parents=True, exist_ok=True)
        run(["git", "clone", "-q", OLAF_REPO, str(src)])
    try:
        run(["git", "-C", str(src), "checkout", "-q", commit])
    except BuildFailed:
        run(["git", "-C", str(src), "fetch", "-q", "origin"])
        run(["git", "-C", str(src), "checkout", "-q", commit])
    # Upstream's gcc targets fail on GCC 14 (realpath() undeclared under -std=c11): add _DEFAULT_SOURCE.
    mk = (src / "Makefile").read_text()
    (src / "Makefile.needlestack").write_text(mk.replace("-std=c11", "-std=c11 -D_DEFAULT_SOURCE")
                                              .replace("-std=gnu11", "-std=gnu11 -D_DEFAULT_SOURCE"))
    log("building libolaf")
    run(["make", "-s", "-f", "Makefile.needlestack", "lib"], cwd=str(src))
    run([python, "-m", "pip", "install", "-q", "cffi", "setuptools"])
    # The binding finds libolaf.so beside itself ($ORIGIN), not in the source tree.
    setup_py = (src / "python-wrapper/setup.py").read_text()
    if RPATH_FROM not in setup_py:
        raise BuildFailed("Olaf's python-wrapper/setup.py changed: the rpath patch doesn't apply")
    (src / "python-wrapper/setup_needlestack.py").write_text(setup_py.replace(RPATH_FROM, RPATH_TO))
    for old in list(src.glob("olaf_cffi*.so")) + [src / "olaf_cffi.c", src / "olaf_cffi.o"]:
        old.unlink(missing_ok=True)
    log("building the olaf_cffi binding")
    # GCC 14 made incompatible-pointer-types an error; the wrapper's stale olaf_db_* prototypes are never called.
    env = {**os.environ, "CFLAGS": "-Wno-error=incompatible-pointer-types -D_DEFAULT_SOURCE"}
    run([python, "python-wrapper/setup_needlestack.py"], cwd=str(src), env=env)
    out.mkdir(parents=True, exist_ok=True)
    for f in [src / "bin/libolaf.so", *src.glob("olaf_cffi*.so")]:
        shutil.copy2(f, out / f.name)
    (out / "COMMIT").write_text(commit + "\n")
    check = ("import sys; sys.path.insert(0, sys.argv[1]); from olaf_cffi import lib; c = lib.olaf_config_default(); "
             "print(c.audioSampleRate, c.audioStepSize)")
    rate_step = run([python, "-c", check, str(out)]).split()
    log(f"Olaf {commit} built in {out} (sample rate {rate_step[0]}, step {rate_step[1]})")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default=str(Path.home() / ".local/share/needlestack/olaf"))
    ap.add_argument("--src", default=str(Path.home() / ".local/share/needlestack/src/Olaf"))
    a = ap.parse_args(argv)
    need = missing()
    if need:
        print(f"needs: {' '.join(need)} (sudo apt-get install {' '.join(need)})", file=sys.stderr)
        return 2
    try:
        build(a.out, a.src)
    except BuildFailed as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
