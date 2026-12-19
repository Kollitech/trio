"""Packaging for `pipx install git+https://github.com/Kolltiech/trio` (and `pip install .`).

The commands in bin/ are installed as they are; the shared trio_*.py modules next to them are
installed as top-level modules so every command can import them. The lists are read from bin/
so a new file there is packaged without touching this file."""
from pathlib import Path
from setuptools import setup

BIN = Path(__file__).resolve().parent / "bin"
modules = sorted(p.stem for p in BIN.glob("trio_*.py"))
scripts = sorted("bin/" + p.name for p in BIN.iterdir()
                 if p.is_file() and p.suffix != ".py" and not p.name.startswith("."))

setup(package_dir={"": "bin"}, py_modules=modules, scripts=scripts)
