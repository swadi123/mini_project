
import ast
from pathlib import Path


IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
}


def get_python_files(repository_path):
    """Find Python files without scanning ignored folders."""
    root = Path(repository_path)
    files = []

    for path in root.rglob("*.py"):
        if any(part in IGNORED_DIRS for part in path.parts):
            continue

        files.append(path)

    return sorted(files)


def module_name_for_file(path, root):
    """Convert a file path into a Python module name."""
    relative = path.relative_to(root).with_suffix("")
    parts = list(relative.parts)

    if parts and parts[-1] == "__init__":
        parts.pop()

    return ".".join(parts)


def analyze_project(repository_path):
    """
    Map Python files, their imports, defined functions,
    and calls to functions imported from other project files.
    """
    root = Path(repository_path).resolve()
    files = get_python_files(root)

    module_to_file = {}
    file_data = {}

    # First pass: identify files and their functions.
    for path in files:
        module = module_name_for_file(path, root)

        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except (OSError, SyntaxError, UnicodeDecodeError):
            print(f"Skipping unreadable or invalid file: {path.name}")
            continue

        functions = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

        module_to_file[module] = path
        file_data[path] = {
            "module": module,
            "tree": tree,
            "functions": functions,
            "imports": [],
            "calls": [],
        }

    # Second pass: resolve imports and function calls.
    for path, data in file_data.items():
        tree = data["tree"]
        imported_modules = {}
        imported_functions = {}

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    module = alias.name
                    imported_modules[alias.asname or module.split(".")[0]] = module

                    if module in module_to_file:
                        data["imports"].append(module_to_file[module])

            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""

                # Resolve relative imports such as from . import utils.
                if node.level:
                    package_parts = data["module"].split(".")[:-1]
                    remove_count = node.level - 1

                    if remove_count:
                        package_parts = package_parts[:-remove_count]

                    if module:
                        package_parts.extend(module.split("."))

                    module = ".".join(package_parts)

                if module in module_to_file:
                    data["imports"].append(module_to_file[module])

                for alias in node.names:
                    if alias.name == "*":
                        continue

                    function_name = alias.asname or alias.name
                    imported_functions[function_name] = (
                        module,
                        alias.name,
                    )

                    # Also recognise: from package import submodule
                    submodule = (
                        f"{module}.{alias.name}" if module else alias.name
                    )
                    if submodule in module_to_file:
                        data["imports"].append(module_to_file[submodule])

        # Find calls such as calculate_total() or c.calculate_total().
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue

            if isinstance(node.func, ast.Name):
                function_name = node.func.id

                if function_name in imported_functions:
                    source_module, original_name = (
                        imported_functions[function_name]
                    )
                    source_path = module_to_file.get(source_module)

                    if (
                        source_path
                        and original_name
                        in file_data[source_path]["functions"]
                    ):
                        data["calls"].append(
                            (source_path, original_name)
                        )

            elif isinstance(node.func, ast.Attribute):
                if isinstance(node.func.value, ast.Name):
                    alias = node.func.value.id
                    module = imported_modules.get(alias)
                    source_path = module_to_file.get(module)

                    if (
                        source_path
                        and node.func.attr
                        in file_data[source_path]["functions"]
                    ):
                        data["calls"].append(
                            (source_path, node.func.attr)
                        )

        # Remove duplicate relationships.
        data["imports"] = sorted(set(data["imports"]))
        data["calls"] = sorted(
            set(data["calls"]),
            key=lambda item: (str(item[0]), item[1]),
        )

    return root, file_data


def print_project_map(repository_path):
    """Display the discovered project relationships."""
    root, file_data = analyze_project(repository_path)

    print("\n========== PYTHON PROJECT MAP ==========")
    print(f"Project: {root}")
    print(f"Python files analysed: {len(file_data)}")

    for path, data in sorted(file_data.items()):
        print(f"\nFILE: {path.relative_to(root)}")

        if data["functions"]:
            print("  Functions:")
            for name in sorted(data["functions"]):
                print(f"    - {name}")

        if data["imports"]:
            print("  Imports project files:")
            for imported_path in data["imports"]:
                print(f"    - {imported_path.relative_to(root)}")

        if data["calls"]:
            print("  Calls imported functions:")
            for source_path, function_name in data["calls"]:
                print(
                    f"    - {function_name}() "
                    f"from {source_path.relative_to(root)}"
                )

    print("\n========== END OF PROJECT MAP ==========")


if __name__ == "__main__":
    folder = input("Enter the Python project folder path: ").strip()
    folder = folder.strip('"')

    if not Path(folder).is_dir():
        print("Error: That folder does not exist.")
    else:
        print_project_map(folder)
