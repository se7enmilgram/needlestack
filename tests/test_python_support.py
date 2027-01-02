"""requires-python = ">=3.11", and the Pi runs 3.13: nothing here may need a newer Python or a module 3.13 removed.

CI runs the suite on 3.11 and 3.13; this catches the commonest slip on a newer interpreter first: Python 3.12's
f-strings (PEP 701) accept what 3.11 refuses - the outer quote reused inside, a backslash or a comment in the
expression - so a module that compiles here can fail to import on 3.11."""
import ast
import io
import re
import sys
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = sorted(p for d in ("src", "tools", "tests") for p in (ROOT / d).rglob("*.py") if "__pycache__" not in p.parts)
REMOVED_IN_313 = ("aifc", "audioop", "cgi", "cgitb", "chunk", "crypt", "imghdr", "mailcap", "msilib", "nis", "nntplib",
                  "ossaudiodev", "pipes", "sndhdr", "spwd", "sunau", "telnetlib", "uu", "xdrlib", "lib2to3",
                  "distutils", "asynchat", "asyncore", "imp", "smtpd")   # (the last five: 3.12)


def _quote(s):
    s = s.lstrip("rRbBuUfF")
    return s[:3] if s[:3] in ('"""', "'''") else s[:1]


def _clash(q, outer):
    return any((len(o) == 1 and q[0] == o) or (len(o) == 3 and q == o) for o in outer)


def _pep701(src):
    """Lines where an f-string uses what only 3.12+ parses."""
    bad, outer = [], []
    for t in tokenize.generate_tokens(io.StringIO(src).readline):
        name = tokenize.tok_name[t.type]
        if name == "FSTRING_START":
            if _clash(_quote(t.string), outer):
                bad.append((t.start[0], "a nested f-string reuses the outer quote"))
            outer.append(_quote(t.string))
        elif name == "FSTRING_END":
            outer.pop()
        elif outer and name == "STRING":
            if _clash(_quote(t.string), outer):
                bad.append((t.start[0], "a string in the expression reuses the outer quote"))
            if "\\" in t.string:
                bad.append((t.start[0], "a backslash in the expression"))
        elif outer and name == "COMMENT":
            bad.append((t.start[0], "a comment in the expression"))
    return bad


@pytest.mark.skipif(sys.version_info < (3, 12), reason="3.11 itself compiles every module (the rest of the suite)")
def test_f_strings_parse_on_python_311():
    bad = [f"{p.relative_to(ROOT)}:{n}: {why}" for p in FILES for n, why in _pep701(p.read_text())]
    assert not bad, bad


def test_the_check_sees_a_311_f_string():
    if sys.version_info < (3, 12):
        pytest.skip("3.12+ tokenizer")
    assert _pep701(r"""x = f'{a['k']}'""" + "\n")
    assert _pep701(r"""x = f"{a.replace('<', '\n')}" """ + "\n")
    assert not _pep701(r"""x = f"{a['k']}" """ + "\n")


def test_syntax_is_311():
    bad = []
    for p in FILES:
        try:
            ast.parse(p.read_text(), feature_version=(3, 11))
        except SyntaxError as e:
            bad.append(f"{p.relative_to(ROOT)}:{e.lineno}: {e.msg}")
    assert not bad, bad


def test_no_module_python_313_removed():
    pat = re.compile(r"^\s*(?:import|from)\s+(" + "|".join(REMOVED_IN_313) + r")\b", re.M)
    bad = [f"{p.relative_to(ROOT)}: {m.group(1)}" for p in FILES for m in pat.finditer(p.read_text())]
    assert not bad, bad
