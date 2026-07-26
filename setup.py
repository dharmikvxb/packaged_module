"""
Convention-driven package compiler.

Only input required: run this from the project root (or set PACKAGE_ROOT
below). Everything else - package name, which modules compile, which stay
public, and which resources ship - is derived from file naming convention.

RULE
----
.pyi / py.typed / .pyd                          -> always PUBLIC (typing/marker, never touched)
dunder module   (__init__.py, __main__.py, ...) -> PUBLIC, shipped as plain source
anything else   .py / .pyx  (_core, session,..) -> PRIVATE, compiled via Cython
non-code files, bare/dunder name                -> PUBLIC resource
non-code files, single-leading-underscore name  -> PRIVATE resource (stripped post-build)

Hardening applied purely for reverse-engineering resistance of the compiled
output (no runtime/import-time effect at all): no embedded signatures or
docstrings, no generated-C line numbers in tracebacks, hidden symbol
visibility + LTO where the platform supports it, and a post-build symbol
strip pass. None of this makes RE impossible - only more expensive.

Two override sets exist below for the rare exception. Nothing else needs
editing per-project.

Usage:
    python setup.py bdist_wheel
"""

from pathlib import Path
import platform
import shutil
import subprocess

from setuptools import Extension, setup
from setuptools.command.build import build as _build
from setuptools.command.build_py import build_py as _build_py
from Cython.Build import cythonize

# --------------------------------------------------------------------------
# The only knobs you should ever need to touch, and usually won't.
# --------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent
PACKAGE_ROOT = ROOT                      # search starts here
IGNORE_DIRS = {"build", "dist", "venv", ".venv", "__pycache__",
                "tests", "test", ".git", "node_modules", "*.egg-info"}
CODE_SUFFIXES = (".py", ".pyx")
ALWAYS_PUBLIC_SUFFIXES = (".pyi", ".pyd")
ALWAYS_PUBLIC_NAMES = {"py.typed"}

# Escape hatches for the rare exception - leave empty normally.
FORCE_PUBLIC = set()     # e.g. {"smart_session/_docs"} -> dotted or path, either works
FORCE_PRIVATE = set()    # same idea, forces compilation even if it'd be public

CYTHON_LANGUAGE_LEVEL = "3"
PY_LIMITED_API_HEX = "0x030A0000"
ABI3_MIN_PYTHON = "cp310"
VERSION_FILE = ROOT / "VERSION"


def read_version():
    if not VERSION_FILE.exists():
        VERSION_FILE.write_text("0.1.0\n")
    return VERSION_FILE.read_text().strip()


PACKAGE_VERSION = read_version()

IS_WINDOWS = platform.system() == "Windows"

if IS_WINDOWS:
    # MSVC has no direct equivalent to -fvisibility/strip; /O2 + whole-program
    # optimization + no debug info is the practical floor here.
    EXTRA_COMPILE_ARGS = ["/O2", "/GL"]
    EXTRA_LINK_ARGS = ["/LTCG"]
else:
    # -fvisibility=hidden: don't export symbols that don't need exporting -> a
    #   smaller, less informative symbol table for anyone running nm/objdump.
    # -flto: link-time optimization, tends to inline and reorganize code so the
    #   compiled layout diverges further from a straightforward source read.
    # -fno-asynchronous-unwind-tables: drop unwind metadata that otherwise maps
    #   fairly cleanly back to function boundaries.
    EXTRA_COMPILE_ARGS = ["-O3", "-fvisibility=hidden", "-flto", "-fno-asynchronous-unwind-tables"]
    EXTRA_LINK_ARGS = ["-flto", "-Wl,-s"]   # -Wl,-s: strip symbols at link time

STRIP_SYMBOLS_POSTBUILD = True   # belt-and-suspenders re-strip pass on Linux/Mac; no-op on Windows


# --------------------------------------------------------------------------
# Scanner: package path -> classified files. No compiling, no building.
# --------------------------------------------------------------------------
def find_package_dir(root):
    """First directory under root containing __init__.py, skipping IGNORE_DIRS."""
    for candidate in sorted(root.rglob("__init__.py")):
        if not any(part in IGNORE_DIRS for part in candidate.relative_to(root).parts):
            return candidate.parent
    raise FileNotFoundError(f"No package (__init__.py) found under {root}")


def is_dunder(stem):
    return stem.startswith("__") and stem.endswith("__")


def is_private_leaf(stem):
    """Single leading underscore (not dunder) -> private. Bare or dunder -> public."""
    return stem.startswith("_") and not is_dunder(stem)


def dotted_name(package_dir, file_path):
    rel = file_path.relative_to(package_dir.parent).with_suffix("")
    return ".".join(rel.parts)


def pick_source(package_dir, module_path_no_suffix):
    """Prefer .pyx over .py for a given module."""
    for suffix in (".pyx", ".py"):
        candidate = module_path_no_suffix.with_suffix(suffix)
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"Missing source for {module_path_no_suffix}")


def is_forced(name_or_path, forced_set):
    return name_or_path in forced_set or name_or_path.replace(".", "/") in forced_set


def scan(package_dir):
    """Returns (compile_modules, public_py_files, public_resources, private_resources), all relative to ROOT."""
    compile_modules = []      # list of (dotted_name, Path to canonical source)
    public_py_files = []      # relative Paths, shipped as-is
    public_resources = []     # relative Paths, ship in package_data
    private_resources = []    # relative Paths, built then stripped from output
    seen_stems = set()

    for path in sorted(package_dir.rglob("*")):
        if path.is_dir() or any(part in IGNORE_DIRS for part in path.relative_to(ROOT).parts):
            continue

        rel = path.relative_to(ROOT)
        stem_key = path.with_suffix("")  # dedup .py/.pyx pairs to one module

        # 1. always-public typing/marker files (exempt from the underscore rule entirely)
        if path.suffix in ALWAYS_PUBLIC_SUFFIXES or path.name in ALWAYS_PUBLIC_NAMES:
            public_resources.append(rel)
            continue

        # 2. code files: classify by dunder-ness
        if path.suffix in CODE_SUFFIXES:
            if stem_key in seen_stems:
                continue
            seen_stems.add(stem_key)

            dotted = dotted_name(package_dir, stem_key)
            forced_public = is_forced(dotted, FORCE_PUBLIC)
            forced_private = is_forced(dotted, FORCE_PRIVATE)

            public = (is_dunder(path.stem) or forced_public) and not forced_private

            if public:
                public_py_files.append(pick_source(package_dir, stem_key).relative_to(ROOT))
            else:
                compile_modules.append((dotted, pick_source(package_dir, stem_key).relative_to(ROOT)))
            continue

        # 3. everything else: a resource, classified by the same underscore rule
        forced_public = is_forced(rel.as_posix(), FORCE_PUBLIC) or is_forced(str(stem_key), FORCE_PUBLIC)
        forced_private = is_forced(rel.as_posix(), FORCE_PRIVATE) or is_forced(str(stem_key), FORCE_PRIVATE)

        private = (is_private_leaf(path.stem) or forced_private) and not forced_public

        if private:
            private_resources.append(rel)
        else:
            public_resources.append(rel)

    return compile_modules, public_py_files, public_resources, private_resources


PACKAGE_DIR = find_package_dir(PACKAGE_ROOT)
PACKAGE_NAME = PACKAGE_DIR.name
COMPILE_MODULES, PUBLIC_PY_FILES, PUBLIC_RESOURCES, PRIVATE_RESOURCES = scan(PACKAGE_DIR)




PUBLIC_STEMS = {p.stem for p in PUBLIC_PY_FILES}      # e.g. {"__init__"}


from obfuscate_middleware import obfuscate_sources
COMPILE_MODULES = obfuscate_sources(
    COMPILE_MODULES,
    package_dir=PACKAGE_DIR,
    root=ROOT,
    keep_names=PUBLIC_STEMS,
)

COMPILED_STEMS = {p[1].stem for p in COMPILE_MODULES}       # e.g. {"_core", "session", ...}
PRIVATE_RESOURCE_RELPATHS = {(ROOT / p).relative_to(PACKAGE_DIR) for p in PRIVATE_RESOURCES}


# --------------------------------------------------------------------------
# Manifest -> Extensions
# --------------------------------------------------------------------------
extensions = [
    Extension(
        dotted,
        [str(src)],
        define_macros=[("Py_LIMITED_API", PY_LIMITED_API_HEX)],
        py_limited_api=True,
        extra_compile_args=EXTRA_COMPILE_ARGS,
        extra_link_args=EXTRA_LINK_ARGS,
    )
    for dotted, src in COMPILE_MODULES
]


# --------------------------------------------------------------------------
# Build steps: ship only public .py, strip compiled sources/private resources,
# and re-strip symbols from the built extensions as a final pass.
# --------------------------------------------------------------------------
class build_py(_build_py):
    def find_package_modules(self, package, package_dir):
        modules = super().find_package_modules(package, package_dir)
        if package != PACKAGE_NAME:
            return modules
        return [m for m in modules if m[1] in PUBLIC_STEMS]


class build(_build):
    def run(self):
        super().run()
        out_dir = Path(self.build_lib) / PACKAGE_NAME

        for stem in COMPILED_STEMS:
            for suffix in (".py", ".pyx", ".c"):
                target = out_dir / f"{stem}{suffix}"
                if target.exists():
                    target.unlink()

        for relpath in PRIVATE_RESOURCE_RELPATHS:
            target = out_dir / relpath
            if target.exists():
                target.unlink()

        if STRIP_SYMBOLS_POSTBUILD and not IS_WINDOWS:
            strip_bin = shutil.which("strip")
            if strip_bin:
                for compiled_file in out_dir.rglob("*.so"):
                    subprocess.run([strip_bin, "--strip-unneeded", str(compiled_file)], check=False)


setup(
    name=PACKAGE_NAME,
    version=PACKAGE_VERSION,
    packages=[PACKAGE_NAME],
    cmdclass={"build": build, "build_py": build_py},
    ext_modules=cythonize(
        extensions,
        build_dir=str(ROOT / "build" / "cython"),
        compiler_directives={
            "language_level": CYTHON_LANGUAGE_LEVEL,
            "boundscheck": False,
            "wraparound": False,
            "cdivision": True,
            "initializedcheck": False,
            "nonecheck": False,
            # RE-hardening: none of these are needed at runtime; all of them
            # make the compiled extension easier to read/trace if left on.
            "embedsignature": False,        # don't bake readable call signatures into the binary
            "emit_code_comments": False,    # don't mirror source line/comment info into the C
            # binding stays True (Cython default): False turns compiled functions into raw
            # builtin_function_or_method objects with no writable __name__/__dict__, which
            # breaks functools.wraps/update_wrapper and any other dynamic function-patching.
            "linetrace": False,
            "profile": False,
        },
        annotate=False,
    ),
    package_data={PACKAGE_NAME: [str((ROOT / p).relative_to(PACKAGE_DIR)) for p in PUBLIC_RESOURCES]},
    options={"bdist_wheel": {"py_limited_api": ABI3_MIN_PYTHON}},
    include_package_data=True,
    zip_safe=False,
)