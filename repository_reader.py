
from pathlib import Path

IGNORED_DIRS = {
    ".git",
    ".venv",
    "__pycache__",
    "node_modules",
}


def list_python_files(repository_path):
    root = Path(repository_path).resolve()

    if not root.is_dir():
        raise ValueError("Repository folder does not exist.")

    files = []

    for path in root.rglob("*.py"):
        relative_path = path.relative_to(root)

        if any(part in IGNORED_DIRS for part in relative_path.parts):
            continue

        if path.is_file():
            files.append(relative_path)

    return sorted(files)


if __name__ == "__main__":
    repository = input("Enter repository folder path: ")

    try:
        files = list_python_files(repository)

        print("\nPython files found:")

        for file in files:
            print(f"- {file}")

        print(f"\nTotal files: {len(files)}")

    except (ValueError, OSError) as error:
        print(f"Error: {error}")
