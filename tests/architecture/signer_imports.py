"""Detektor impor untuk test isolasi kunci signer (review #133 M5)."""

import ast

CLIENT_SIDE_MODULES = frozenset(
    {"taos.signer", "taos.signer.client", "taos.signer.protocol", "taos.signer.paths"}
)
_DYNAMIC_CALLS = frozenset({"import_module", "__import__"})


def resolved_imports(source: str, module: str) -> set[str]:
    """Nama modul yang diimpor, termasuk impor relatif yang di-resolve terhadap `module`."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = _base(node, module)
            if base:
                found.add(base)
                found.update(f"{base}.{alias.name}" for alias in node.names)
    return found


def _base(node: ast.ImportFrom, module: str) -> str:
    if node.level == 0:
        return node.module or ""
    package = module.split(".")[: -node.level]
    return ".".join([*package, *([node.module] if node.module else [])])


def dynamic_import_findings(source: str) -> list[str]:
    """Panggilan impor dinamis, dan string yang menamai modul signer sisi-server."""
    findings: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and _call_name(node) in _DYNAMIC_CALLS:
            findings.append(f"dynamic import via {_call_name(node)}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            name = node.value.strip()
            if name.startswith("taos.signer.") and _top(name) not in CLIENT_SIDE_MODULES:
                findings.append(f"string names {name}")
    return findings


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _top(name: str) -> str:
    return ".".join(name.split(".")[:3])
