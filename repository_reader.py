
from pathlib import Path

IGNORED_DIRS = {
    ".git",
    ".venv",
    "__pycache__",
    "node_modules",
    "build",
    "dist",
    "out",
}

SUPPORTED_EXTENSIONS = {
    ".py",
    ".c",
    ".h",
    ".cpp",
    ".cc",
    ".cxx",
    ".hpp",
    ".hh",
    ".hxx",
}


def list_source_files(repository_path):
    """List supported source files recursively, excluding ignored folders."""
    root = Path(repository_path).resolve()

    if not root.is_dir():
        raise ValueError("Repository folder does not exist.")

    files = []

    for path in root.rglob("*"):
        relative_path = path.relative_to(root)

        if any(part in IGNORED_DIRS for part in relative_path.parts):
            continue

        if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS:
            files.append(relative_path)

    return sorted(files)


def list_python_files(repository_path):
    """Keep compatibility with the existing Python-only agent."""
    return [
        path
        for path in list_source_files(repository_path)
        if path.suffix.lower() == ".py"
    ]


def list_cpp_files(repository_path):
    """List C and C++ source/header files."""
    c_cpp_extensions = {
        ".c", ".h", ".cpp", ".cc", ".cxx",
        ".hpp", ".hh", ".hxx",
    }

    return [
        path
        for path in list_source_files(repository_path)
        if path.suffix.lower() in c_cpp_extensions
    ]


def read_source_file(repository_path, relative_path):
    """Safely read a supported source file inside the repository."""
    root = Path(repository_path).resolve()
    file_path = (root / relative_path).resolve()

    if not file_path.is_relative_to(root):
        raise ValueError("File is outside the repository.")

    if not file_path.is_file():
        raise FileNotFoundError("Source file does not exist.")

    if file_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise ValueError("Unsupported source file type.")

    return file_path.read_text(encoding="utf-8-sig")


def read_python_file(repository_path, relative_path):
    """Keep compatibility with the existing Python agent."""
    file_path = Path(relative_path)

    if file_path.suffix.lower() != ".py":
        raise ValueError("Expected a Python file.")

    return read_source_file(repository_path, relative_path)


if __name__ == "__main__":
    repository = input("Enter repository folder path: ").strip()

    try:
        files = list_source_files(repository)

        print("\nSupported source files found:")

        for file in files:
            print(f"- {file}")

        print(f"\nTotal files: {len(files)}")

        if files:
            print("\nReading first source file:")
            print(read_source_file(repository, files[0]))

    except (ValueError, OSError) as error:
        print(f"Error: {error}")
