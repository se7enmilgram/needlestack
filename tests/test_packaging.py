"""A wheel (or a non-editable `pip install .`) carries every non-Python file the code reads at run time.

The code reads only files inside the package: the contracts (schemas, OpenAPI, fixtures) through
needlestack/contracts/data, a symlink to the repository's contracts/; each component's setup.toml; the shipped page.
pyproject's [tool.setuptools.package-data] has to list them all, or an installed copy fails where a clone works."""
import glob
import re
import tomllib
from pathlib import Path

import needlestack
import needlestack.contracts as vc

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "src" / "needlestack"


def _package_data():
    t = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]
    assert t["packages"]["find"].get("namespaces") is True         # data-only folders are packages; their files come only from package-data
    covered = set()
    for pkg, patterns in t["package-data"].items():
        d = ROOT / "src" / Path(*pkg.split("."))
        assert (d / "__init__.py").is_file(), pkg
        for pat in patterns:
            covered |= {Path(p) for p in glob.glob(str(d / pat), recursive=True) if Path(p).is_file()}
    return covered


def _data_files():
    """Every non-Python file under the package, through the contracts symlink."""
    out = set()
    for p in glob.glob(str(PKG / "**" / "*"), recursive=True):
        p = Path(p)
        if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".py", ".pyc"):
            out.add(p)
    return out


def test_every_non_python_file_in_the_package_is_package_data():
    missing = sorted(str(p.relative_to(PKG)) for p in _data_files() - _package_data())
    assert not missing, f"not in [tool.setuptools.package-data]: {missing}"


def test_the_contracts_the_code_reads_are_inside_the_package():
    link = PKG / "contracts" / "data"
    assert link.is_symlink() and link.resolve() == ROOT / "contracts"
    assert vc.CONTRACTS == link and vc.SCHEMAS.is_dir() and vc.OPENAPI.is_file()
    shipped = _package_data()
    every = {p for p in glob.glob(str(link / "**" / "*"), recursive=True) if Path(p).is_file()}
    assert every and {Path(p) for p in every} <= shipped
    assert len(vc.all_schema_files()) == len(list((ROOT / "contracts" / "schemas").glob("*.schema.json")))


def test_no_module_reads_files_from_outside_the_package():
    # parents[N] of a module's __file__ beyond the package root would be the repository: absent from a wheel.
    bad = []
    for p in PKG.rglob("*.py"):
        for n, line in enumerate(p.read_text().splitlines(), 1):
            if re.search(r"__file__\)?(\.resolve\(\))?\.parents\[\d\]", line) or "REPO /" in line:
                bad.append(f"{p.relative_to(PKG)}:{n}")
    assert not bad, bad


def test_one_version():
    t = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert "version" not in t["project"] and "version" in t["project"]["dynamic"]
    assert t["tool"]["setuptools"]["dynamic"]["version"] == {"attr": "needlestack.__version__"}
    assert re.fullmatch(r"\d+\.\d+\.\d+((a|b|rc)\d+)?", needlestack.__version__)


def test_the_cli_says_its_version_and_so_does_component_status():
    import io
    from needlestack import cli
    from needlestack.component import Component
    out = io.StringIO()
    assert cli.main(["--version"], out=out) == 0 and out.getvalue() == f"needlestack {needlestack.__version__}\n"
    s = Component("catalog").status()
    assert s["version"] == needlestack.__version__
    vc.validate("api#/$defs/component_status", s)


def test_the_changelog_starts_with_this_version():
    log = (ROOT / "CHANGELOG.md").read_text()
    first = re.search(r"^## (\S+)", log, re.M).group(1)
    assert first == needlestack.__version__, f"CHANGELOG.md's newest entry is {first}"
    assert "(CHANGELOG.md)" in (ROOT / "README.md").read_text()


def test_every_script_with_a_shebang_is_executable_in_git():
    """README says ./setup.sh: a fresh clone must be able to run it (RC1: it was 100644 and failed)."""
    import subprocess
    root = Path(__file__).resolve().parents[1]
    out = subprocess.run(["git", "ls-files", "-s"], cwd=root, capture_output=True, text=True, check=True).stdout
    bad = []
    for line in out.splitlines():
        meta, path = line.split("\t", 1)
        if meta.split()[0] == "100644" and (root / path).is_file() and (root / path).read_bytes()[:2] == b"#!":
            bad.append(path)
    assert not bad, f"not executable in git: {bad}"
