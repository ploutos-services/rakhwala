"""The program set the import scan enumerates: every program a manifest
command or check_command names, with the modules of `api/` and of the root it reaches by import —
transitively, read off the source — and every module of `logic/` and `commands/`. The tests are not in it. Nothing in the
application imports this.

    import programs
    programs.program_set()    -> {repo-relative path: source text}
"""
import ast
import json
import pathlib
import shlex

from settings_folder import FOLDER

ROOT = pathlib.Path(__file__).resolve().parent.parent
API = ROOT / "api"
LOGIC = ROOT / "logic"
COMMANDS = ROOT / "commands"


def manifest_programs():
    """The script each manifest `command` and `check_command` runs, by its path in the tree."""
    m = json.loads((FOLDER / "service.json").read_text())
    out = set()
    for e in m["identity"]["entrypoints"]:
        for cmd in (e.get("command"), e.get("check_command")):
            for word in shlex.split(cmd or ""):
                if word.endswith(".py") and (ROOT / word).is_file():
                    out.add(word)
    return sorted(out)


def _imports(path):
    tree = ast.parse(path.read_text())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.split(".")[0])
    return names


def program_set():
    """{repo-relative path: source}: the manifest's programs, the modules of api/ and the root they reach, and
    every module of logic/ and commands/ and of one household's own `ours`."""
    seen, todo = {}, [ROOT / p for p in manifest_programs()] + sorted(LOGIC.glob("*.py")) + sorted(COMMANDS.glob("*.py")) + sorted((FOLDER / "ours").glob("*.py"))
    while todo:
        path = todo.pop()
        rel = str(path.relative_to(ROOT if path.is_relative_to(ROOT) else FOLDER))
        if rel in seen:
            continue
        seen[rel] = path.read_text()
        for name in _imports(path):
            todo += [m for m in (API / f"{name}.py", ROOT / f"{name}.py") if m.is_file()]
    return dict(sorted(seen.items()))


def client_imports(path_or_source, clients):
    """The network client libraries a module imports, of the `clients` set."""
    src = path_or_source if "\n" in path_or_source else pathlib.Path(path_or_source).read_text()
    tree = ast.parse(src)
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name in clients or a.name.split(".")[0] in clients:
                    out.add(a.name if a.name in clients else a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            mod = node.module
            if mod in clients or mod.split(".")[0] in clients:
                out.add(mod if mod in clients else mod.split(".")[0])
    return sorted(out)
