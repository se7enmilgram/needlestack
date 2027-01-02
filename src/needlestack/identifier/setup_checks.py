"""Setup for the identifier (identifier/setup.toml)."""
from __future__ import annotations

from pathlib import Path

from needlestack.setup import Answer, SetupCheckFailed


def olaf_suggest(ctx):
    """Where setup builds Olaf: <data>/olaf."""
    return str(ctx.paths.data / "olaf")


def audio_suggest(ctx):
    """One machine without the stream component: listen to the input itself."""
    return "device" if ctx.role == "single" and "stream" not in ctx.here else None


def _has_build(d):
    return d.is_dir() and bool(list(d.glob("libolaf*"))) and bool(list(d.glob("olaf_cffi*")))


def ready(ctx):
    """The identifier can't start without Olaf (engine.factory raises): its unit waits until olaf_dir holds a build."""
    d = ctx.get("identifier.olaf_dir")
    if d and _has_build(Path(d).expanduser()):
        return None
    return ("not started: it needs Olaf. Run `needlestack setup identifier` and answer yes to the build "
            "(or python -m needlestack.identifier.olaf_build --out DIR, then set [identifier] olaf_dir)")


def olaf_dir(value, ctx, build=None):
    """The directory must hold Olaf's library and cffi module; setup offers to build the pinned commit there (decision 103)."""
    if not value:
        return "no Olaf yet: the identifier can't make prints until it's set (docs/identifier.md)"
    given = value
    if "{data}" in value:
        if ctx is None:
            raise SetupCheckFailed(f"{value}: {{data}} is the data directory, which only setup knows: give the full path")
        value = value.replace("{data}", str(ctx.paths.data))
    note = _olaf_dir(value, ctx, build)
    return note if value == given else Answer(value, note)


def _olaf_dir(value, ctx, build):
    d = Path(value).expanduser()
    if not d.is_absolute():                            # a unit runs in /, setup wherever it was started: never relative
        raise SetupCheckFailed(f"{value} is a relative path: give the full path (e.g. {_example(ctx)})")
    if not _has_build(d):
        if ctx is None:
            raise SetupCheckFailed(f"{value} has no Olaf build (libolaf + olaf_cffi): "
                                   "python -m needlestack.identifier.olaf_build --out DIR")
        dry = _build(d, ctx, build)
        if dry:
            return dry
    commit = d / "COMMIT"
    return f"Olaf {commit.read_text().strip()[:12]}" if commit.is_file() else "Olaf found (no COMMIT file names its version)"


def _example(ctx):
    return str(ctx.paths.data / "olaf") if ctx is not None else "~/.local/share/needlestack/olaf"


def _build(d, ctx, build=None):
    from needlestack.identifier import olaf_build as ob
    src, repo = ctx.paths.data / "src/Olaf", ctx.paths.olaf_src or ob.OLAF_REPO
    if ctx.offline and not ctx.paths.olaf_src and not (src / ".git").is_dir():
        raise SetupCheckFailed(f"{d} has no Olaf build, and building one fetches {ob.OLAF_REPO} (setup is offline): "
                               "give setup a copy of Olaf's repository with --olaf-src DIR (docs/minimal.md)")
    where = f"from {repo}" if ctx.paths.olaf_src else ("from " + str(src) if (src / ".git").is_dir() else f"fetches {repo}")
    if not ctx.io.yesno("identifier.olaf_dir:build", f"Build Olaf {ob.OLAF_COMMIT[:12]} into {d} now? ({where}; a few minutes)", True):
        raise SetupCheckFailed(f"{d} has no Olaf build: answer yes to build it, or give a directory that has one")
    if getattr(ctx, "dry", False):                     # a dry run clones and builds nothing
        return f"[dry-run] would build Olaf {ob.OLAF_COMMIT[:12]} into {d} ({where})"
    need = ob.missing()
    if need:
        raise SetupCheckFailed(f"building Olaf needs {' '.join(need)}: sudo apt-get install {' '.join(need)}")
    try:
        (build or ob.build)(d, src, python=str(ctx.paths.python), log=ctx.note, repo=repo, offline=ctx.offline,
                            wheels=ctx.paths.wheels)
    except (ob.BuildFailed, OSError) as e:
        raise SetupCheckFailed(f"the Olaf build failed: {e}")
