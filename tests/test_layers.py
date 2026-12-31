"""The package in layers that import only downward: base, sources, search, reply, entries. Plumbing (short links,
the protocol, the progress line, the shared container) is for the reply and the entries only."""
import ast
import os
import re
import unittest

from letsfly import models

ROOT = os.path.dirname(models.__file__)
# tests/run.sh leaves bin/, docker/ and datasets/ next to the tests
HERE = os.path.dirname(os.path.abspath(__file__))
BASE = ["letsfly.models", "letsfly.errors", "letsfly.airports"]
# Lowest first: each layer imports its own and the ones before it
LAYERS = [BASE, ["letsfly.sources"], ["letsfly.search"], ["letsfly.tools"],
          ["letsfly.__main__", "letsfly.mcp.server", "letsfly.cli.run", "letsfly.cli.text",
           "letsfly.cli.args", "letsfly.cli.audit"]]
PLUMBING = ["letsfly.links", "letsfly.mcp.protocol", "letsfly.mcp.check", "letsfly.cli.progress", "letsfly.cli.shared"]
REPLY = 3


def modules():
    """{dotted name: path} of every module in the package."""
    found = {}
    for folder, _, files in os.walk(ROOT):
        for name in files:
            if name.endswith(".py"):
                dotted = os.path.relpath(os.path.join(folder, name), ROOT)[:-3].replace(os.sep, ".")
                found["letsfly." + dotted.removesuffix(".__init__")] = os.path.join(folder, name)
    return found


def scripts():
    """{path in the repo: path} of every Python file outside the package that tests/run.sh copies, without the ._ files
    the tar of macOS adds."""
    return {os.path.relpath(os.path.join(folder, name), HERE): os.path.join(folder, name)
            for folder, _, files in os.walk(HERE) for name in files if name.endswith(".py") and not name.startswith("._")}


def tree(path):
    with open(path, encoding="utf-8") as f:
        return ast.parse(f.read())


def source(node, name, known):
    """The absolute module a from-import names, a relative one resolved from the module name it is in."""
    if not node.level:
        return node.module or ""
    package = name if known.get(name, "").endswith("__init__.py") else name.rpartition(".")[0]
    for _ in range(node.level - 1):
        package = package.rpartition(".")[0]
    return f"{package}.{node.module}" if node.module else package


def imports(name, path, known):
    """The letsfly modules a file imports; from X import Y counts X.Y when Y is a module."""
    found = set()
    for node in ast.walk(tree(path)):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names if alias.name.startswith("letsfly")}
        elif isinstance(node, ast.ImportFrom) and (module := source(node, name, known)).startswith("letsfly"):
            for alias in node.names:
                found.add(f"{module}.{alias.name}" if f"{module}.{alias.name}" in known else module)
    return found


def inside(name, prefixes):
    return any(name == p or name.startswith(p + ".") for p in prefixes)


def upward(layer, allowed):
    """Each import of a module in layer that is not in allowed or in layer itself."""
    known = modules()
    return sorted(f"{name} imports {target}" for name, path in known.items() if inside(name, layer)
                  for target in imports(name, path, known) if not inside(target, allowed + layer))


def rank(name):
    """The layer a module is in, len(LAYERS) for plumbing, None when no table names it."""
    for n, layer in enumerate(LAYERS):
        if inside(name, layer):
            return n
    return len(LAYERS) if inside(name, PLUMBING) else None


def packages(known):
    """The packages with an __init__: from outside, only the package itself is imported, never a module in it."""
    return [name for name, path in known.items() if path.endswith("__init__.py")]


class Layers(unittest.TestCase):
    def test_google_source_imports_nothing_above(self):
        self.assertEqual(upward(["letsfly.sources.google"], BASE + ["letsfly.sources.egress"]), [])

    def test_metasearch_source_imports_nothing_above(self):
        self.assertEqual(upward(["letsfly.sources.metasearch"], BASE + ["letsfly.sources.egress"]), [])

    def test_search_layer_imports_nothing_above(self):
        self.assertEqual(upward(["letsfly.search"], BASE + ["letsfly.sources"]), [])

    def test_layers_whole_table(self):
        known = modules()
        self.assertEqual([name for name in known if rank(name) is None], [])
        wrong = []
        for name, path in known.items():
            for target in imports(name, path, known):
                mine, theirs = rank(name), rank(target)
                if mine == len(LAYERS):
                    ok = theirs == 0 or theirs == len(LAYERS)
                elif theirs == len(LAYERS):
                    ok = mine >= REPLY
                else:
                    ok = theirs <= mine
                outer = next((p for p in packages(known) if inside(target, [p]) and target != p), None)
                if outer and not inside(name, [outer]):
                    wrong.append(f"{name} imports {target}, inside {outer}")
                if not ok:
                    wrong.append(f"{name} imports {target}")
        self.assertEqual(sorted(wrong), [])

    def test_no_private_name_crosses_modules(self):
        known = modules()
        # Folders without an __init__ are no module of their own, but letsfly.sources.x is reached through them
        roots = {".".join(name.split(".")[:n]) for name in known for n in range(1, name.count(".") + 2)}
        crossing = []
        for name, path in known.items():
            aliases = {}
            for node in ast.walk(tree(path)):
                if isinstance(node, ast.ImportFrom) and (module := source(node, name, known)).startswith("letsfly"):
                    for alias in node.names:
                        if f"{module}.{alias.name}" in known:
                            aliases[alias.asname or alias.name] = f"{module}.{alias.name}"
                        elif alias.name.startswith("_"):
                            crossing.append(f"{name} imports {module}.{alias.name}")
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        aliases[alias.asname or alias.name.partition(".")[0]] = alias.name if alias.asname else \
                            alias.name.partition(".")[0]

            def module_of(node):
                """The letsfly module an expression names, through attributes: google.client is a module too."""
                if isinstance(node, ast.Name):
                    return aliases.get(node.id)
                if isinstance(node, ast.Attribute) and (outer := module_of(node.value)):
                    return f"{outer}.{node.attr}" if f"{outer}.{node.attr}" in roots else None
                return None
            for node in ast.walk(tree(path)):
                if (isinstance(node, ast.Attribute) and node.attr.startswith("_") and not node.attr.startswith("__")
                        and (owner := module_of(node.value)) in roots):
                    crossing.append(f"{name} uses {owner}.{node.attr}")
        self.assertEqual(sorted(set(crossing)), [])

    def test_a_source_domain_is_named_only_in_its_module(self):
        with open(os.path.join(HERE, "bin", "flights"), encoding="utf-8") as f:
            hosts = re.search(r"^ALLOW=(\S+)$", f.read(), re.M).group(1).split(",")
        for host in hosts:
            # api.example.com and example.com are example.com; api.example.com.ar is example.com.ar
            domain = re.search(r"[^.]+\.((com|co|net|org)\.)?[^.]+$", host).group()
            naming = set()
            for name, path in modules().items():
                with open(path, encoding="utf-8") as f:
                    if domain in f.read().lower():
                        # A source can be a package, letsfly.sources.google: its modules count as one
                        naming.add(".".join(name.split(".")[:3]))
            self.assertEqual([name for name in sorted(naming) if not name.startswith("letsfly.sources.")], [], domain)
            self.assertEqual(len(naming), 1, f"{domain} is named in {sorted(naming)}")

    def test_every_module_opens_with_its_job(self):
        known = modules() | scripts()
        self.assertTrue({"letsfly.tools", "bin/release.py", "docker/proxy.py", "datasets/airports.py", "test_layers.py"} <= set(known))
        self.assertEqual(sorted(name for name, path in known.items() if not ast.get_docstring(tree(path))), [])
