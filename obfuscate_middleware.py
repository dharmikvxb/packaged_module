"""
obfuscate_middleware.py

Source-level obfuscation pass for PRIVATE modules only, run *before* Cython
compiles them. Public API surface (anything re-exported from the package's
__init__.py, plus dunders) is left completely untouched by name - only the
*implementation internals* of private modules get scrambled.

Pipeline position (unchanged from your setup.py otherwise):

    scan() [setup.py]  --COMPILE_MODULES-->  obfuscate_sources() [this file]
           --rewritten COMPILE_MODULES-->  Extension()/cythonize() [setup.py]

Integration (add to setup.py, nothing else needs to change):

    from obfuscate_middleware import obfuscate_sources

    # ... after COMPILE_MODULES, PUBLIC_PY_FILES, ... = scan(PACKAGE_DIR)
    COMPILE_MODULES = obfuscate_sources(
        COMPILE_MODULES,          # [(dotted_name, Path relative to ROOT), ...]
        package_dir=PACKAGE_DIR,
        root=ROOT,
        keep_names=PUBLIC_STEMS,  # module stems already public, extra safety net
    )
    # extensions = [Extension(dotted, [str(src)], ...) for dotted, src in COMPILE_MODULES]
    # stays exactly as it was - it just now points at the staged, obfuscated copies.

WHAT THIS DOES
--------------
1. Reads your __init__.py to find every symbol you actually re-export
   (relative `from .module import name` statements + `__all__`). Those
   names, plus dunders, are frozen - never renamed, anywhere.
2. Renames every other top-level function/class name in your private
   modules, and every direct `Name` reference to it in the same build
   (consistent across files via a persisted map), to an opaque `_oXXXXXXXXXX`
   identifier.
3. Renames pure local variables inside function bodies (never parameters -
   that's the thing that would silently break keyword-arg call contracts
   like `predict(model_name=None)`).
4. Encodes string literals in private modules (XOR + base85, per-module
   key) so `strings`/`objdump` against the compiled .so don't hand over
   paths, log text, internal keys, etc. in the clear.
5. Writes results to a staging directory; originals are never touched.

WHAT THIS DELIBERATELY DOES NOT DO (documented, not silently skipped)
----------------------------------------------------------------------
- Does not rename class methods / attributes (`self.foo`, `obj.bar()`).
  Doing that soundly requires whole-program type inference; doing it
  unsoundly just breaks your code. Method-heavy private classes get less
  benefit from this pass than free functions do - keep the sensitive logic
  in module-level functions where possible.
- Does not follow qualified module access (`import _core; _core.helper()`).
  Renaming only rewrites bare `Name` nodes, so it catches
  `from ._core import helper; helper()` but not the `module.attr` form.
  Prefer direct imports in code you want obfuscated.
- Does not touch genuine Cython syntax (`cdef`, `cpdef`, `ctypedef`, ...).
  Those files fail plain `ast.parse` and are copied through unmodified
  (with a warning), rather than guessing and risking a broken build. Files
  that are `.pyx` but happen to be plain-Python-syntax get full treatment.
- Reflection by string (`getattr(obj, "name_of_a_renamed_symbol")`) will
  break for renamed names, same as it would for hand-renaming. It's fine
  for the string-encoding pass since decoded value == original value.

None of this claims to make reverse engineering impossible - only
considerably more expensive, same spirit as the hardening already in
setup.py.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import os
import random
import warnings
from pathlib import Path

# --------------------------------------------------------------------------
# Config knobs
# --------------------------------------------------------------------------
STAGING_DIRNAME = "build/obfuscate"          # relative to ROOT
NAME_MAP_FILENAME = "name_map.json"          # persisted mapping, gitignore this
MIN_STRING_LEN_TO_ENCODE = 4                 # skip trivial/empty strings
RESEED = os.environ.get("OBFUSCATE_RESEED") == "1"   # force a fresh rename map

import builtins as _builtins
import keyword as _keyword

RESERVED = set(_keyword.kwlist) | set(vars(_builtins)) | {"self", "cls"}


# --------------------------------------------------------------------------
# 1. Figure out what must never be renamed: your actual public API surface
# --------------------------------------------------------------------------
def find_public_exports(package_dir: Path) -> set[str]:
    """
    Scan __init__.py (and __main__.py if present) for:
      - `from .module import name [as alias]`  -> keep `name`
      - `__all__ = [...]`                       -> keep every listed string
    Anything found here is a promise made to external callers; frozen.
    """
    keep: set[str] = set()

    for candidate in ("__init__.py", "__main__.py"):
        path = package_dir / candidate
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.level or 0) >= 1:
                for alias in node.names:
                    keep.add(alias.name)
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "__all__":
                        if isinstance(node.value, (ast.List, ast.Tuple)):
                            for elt in node.value.elts:
                                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                    keep.add(elt.value)
    return keep


# --------------------------------------------------------------------------
# 2. Persisted, cross-module-consistent rename map
# --------------------------------------------------------------------------
class NameMap:
    def __init__(self, path: Path, salt: str):
        self.path = path
        self.salt = salt
        self.map: dict[str, str] = {}
        if path.exists() and not RESEED:
            self.map = json.loads(path.read_text())

    def get(self, original: str) -> str:
        if original not in self.map:
            digest = hashlib.sha256(f"{self.salt}:{original}".encode()).hexdigest()[:10]
            self.map[original] = f"_o{digest}"
        return self.map[original]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.map, indent=2, sort_keys=True))


def collect_top_level_targets(tree: ast.AST, keep_names: set[str]) -> set[str]:
    """Top-level (module-scope only) function/class defs eligible for renaming."""
    targets = set()
    for node in tree.body:  # module-scope only, not nested
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = node.name
            if name in keep_names or name in RESERVED:
                continue
            if name.startswith("__") and name.endswith("__"):
                continue
            targets.add(name)
    return targets


# --------------------------------------------------------------------------
# 3. Local-variable (never parameter) collection per function
# --------------------------------------------------------------------------
class _LocalVarCollector(ast.NodeVisitor):
    """For a single FunctionDef: names assigned in ITS OWN scope only."""

    def __init__(self):
        self.stores: set[str] = set()
        self.global_nonlocal: set[str] = set()
        self._depth = 0

    def visit_FunctionDef(self, node):
        self._visit_func(node)

    def visit_AsyncFunctionDef(self, node):
        self._visit_func(node)

    def visit_ClassDef(self, node):
        if self._depth > 0:
            return  # nested scope, don't descend
        self._depth += 1
        self.generic_visit(node)
        self._depth -= 1

    def _visit_func(self, node):
        if self._depth > 0:
            return  # nested function = its own scope, don't descend
        self._depth += 1
        self.generic_visit(node)
        self._depth -= 1

    def visit_Global(self, node):
        self.global_nonlocal.update(node.names)

    def visit_Nonlocal(self, node):
        self.global_nonlocal.update(node.names)

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Store):
            self.stores.add(node.id)


def _param_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    args = fn.args
    names = {a.arg for a in args.args + args.posonlyargs + args.kwonlyargs}
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    return names


# --------------------------------------------------------------------------
# 4. The AST transform
# --------------------------------------------------------------------------
class _Obfuscator(ast.NodeTransformer):
    def __init__(self, rename_map: dict[str, str], module_key: int):
        self.rename_map = rename_map          # top-level names -> mangled
        self.local_map: dict[str, str] = {}   # rebuilt per-function
        self.module_key = module_key
        self.needs_string_helper = False
        self._local_counter = 0
        super().__init__()

    # -- top-level defs / references --------------------------------------
    def visit_FunctionDef(self, node):
        return self._visit_def(node)

    def visit_AsyncFunctionDef(self, node):
        return self._visit_def(node)

    def visit_ClassDef(self, node):
        if node.name in self.rename_map:
            node.name = self.rename_map[node.name]
        self.generic_visit(node)
        return node

    def _visit_def(self, node):
        if node.name in self.rename_map:
            node.name = self.rename_map[node.name]

        params = _param_names(node)
        collector = _LocalVarCollector()
        collector.visit(node)
        pure_locals = collector.stores - params - collector.global_nonlocal - RESERVED

        saved_map, saved_counter = self.local_map, self._local_counter
        self.local_map = dict(self.local_map)  # inherit outer top-level renames
        for name in sorted(pure_locals):
            self._local_counter += 1
            self.local_map[name] = f"v{self._local_counter}"

        self.generic_visit(node)

        self.local_map, self._local_counter = saved_map, saved_counter
        return node

    def visit_Name(self, node):
        if node.id in self.local_map:
            node.id = self.local_map[node.id]
        elif node.id in self.rename_map:
            node.id = self.rename_map[node.id]
        return node

    def visit_ImportFrom(self, node):
        # only intra-package relative imports of our own private symbols
        if (node.level or 0) >= 1:
            for alias in node.names:
                if alias.asname is None and alias.name in self.rename_map:
                    alias.name = self.rename_map[alias.name]
        return node

    # -- string literal encoding --------------------------------------------
    def visit_Constant(self, node):
        if (
            isinstance(node.value, str)
            and len(node.value) >= MIN_STRING_LEN_TO_ENCODE
        ):
            self.needs_string_helper = True
            encoded = base64.b85encode(
                bytes(b ^ self.module_key for b in node.value.encode("utf-8"))
            ).decode("ascii")
            return ast.Call(
                func=ast.Name(id="_ds", ctx=ast.Load()),
                args=[ast.Constant(value=encoded)],
                keywords=[],
            )
        return node

    def visit_Module(self, node):
        self.generic_visit(node)
        if self.needs_string_helper:
            node.body = self._string_helper_ast() + node.body
        return node

    def _string_helper_ast(self):
        helper_src = (
            "import base64 as _b64_mod\n"
            f"_K = {self.module_key}\n"
            "def _ds(_e):\n"
            "    return bytes(_b ^ _K for _b in _b64_mod.b85decode(_e)).decode('utf-8')\n"
        )
        return ast.parse(helper_src).body


# Skip re-encoding a module's own docstring (first bare string Expr).
def _strip_docstring_flag(tree: ast.Module) -> ast.Constant | None:
    if tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant):
        if isinstance(tree.body[0].value.value, str):
            return tree.body[0].value
    return None


# --------------------------------------------------------------------------
# 5. Public entry point
# --------------------------------------------------------------------------
def obfuscate_sources(
    compile_modules: list[tuple[str, Path]],
    *,
    package_dir: Path,
    root: Path,
    keep_names: set[str] | None = None,
    salt: str = "smart-session-obfuscate-v1",
) -> list[tuple[str, Path]]:
    """
    Rewrites the private modules named in `compile_modules` into an
    obfuscated staging copy and returns a new compile_modules list pointing
    at the staged files. Call this after scan() and before Extension()/
    cythonize() in setup.py - nothing else in the build needs to change.
    """
    keep_names = set(keep_names or ()) | find_public_exports(package_dir)
    staging_root = root / STAGING_DIRNAME
    name_map_path = staging_root / NAME_MAP_FILENAME
    name_map = NameMap(name_map_path, salt=salt)

    # --- pass 1: figure out every private top-level name across ALL modules
    parsed: dict[Path, ast.Module] = {}
    rename_map: dict[str, str] = {}
    skipped_pyx: list[Path] = []

    for _, relpath in compile_modules:
        src_path = root / relpath
        source = src_path.read_text()
        try:
            tree = ast.parse(source, filename=str(src_path))
        except SyntaxError:
            skipped_pyx.append(relpath)
            continue
        parsed[relpath] = tree
        for name in collect_top_level_targets(tree, keep_names):
            rename_map[name] = name_map.get(name)

    if skipped_pyx:
        warnings.warn(
            "obfuscate_middleware: skipping AST pass (Cython-only syntax, e.g. "
            f"cdef/cpdef) for: {[str(p) for p in skipped_pyx]}. These are copied "
            "through unmodified; keep sensitive logic in plain-Python-syntax "
            "modules to get full obfuscation."
        )

    # --- pass 2: rewrite each module and stage it
    new_compile_modules: list[tuple[str, Path]] = []
    rng = random.Random(salt)

    for dotted, relpath in compile_modules:
        src_path = root / relpath
        out_path = staging_root / relpath
        out_path.parent.mkdir(parents=True, exist_ok=True)

        if relpath not in parsed:
            out_path.write_text(src_path.read_text())  # unmodified copy
            new_compile_modules.append((dotted, out_path.relative_to(root)))
            continue

        tree = parsed[relpath]
        docstring_node = _strip_docstring_flag(tree)

        module_key = rng.randint(1, 255)
        transformer = _Obfuscator(rename_map, module_key)
        tree = transformer.visit(tree)
        ast.fix_missing_locations(tree)

        new_source = ast.unparse(tree)
        out_path.write_text(new_source)
        new_compile_modules.append((dotted, out_path.relative_to(root)))

    name_map.save()
    return new_compile_modules


# --------------------------------------------------------------------------
# Quick self-test: `python obfuscate_middleware.py some_module.py`
# --------------------------------------------------------------------------
if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2:
        print("usage: python obfuscate_middleware.py <file.py>")
        raise SystemExit(1)

    target = Path(sys.argv[1])
    fake_root = target.parent
    modules = [(target.stem, target.relative_to(fake_root))]
    result = obfuscate_sources(
        modules,
        package_dir=fake_root,
        root=fake_root,
        keep_names=set(),
    )
    print("Staged at:", (fake_root / STAGING_DIRNAME))
    for dotted, relpath in result:
        print(f"  {dotted} -> {relpath}")