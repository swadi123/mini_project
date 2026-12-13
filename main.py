
import ast
import json
import os
import re
import sys
import subprocess
import tempfile
import shutil
from pathlib import Path
from datetime import datetime

from dotenv import load_dotenv
from groq import Groq


# ============================================================
# CODEPILOT AI - PYTHON CODE ANALYSIS AGENT
# ============================================================

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR / ".env")

API_KEY = os.getenv("GROQ_API_KEY")
MODEL = "openai/gpt-oss-120b"

TEST_TIMEOUT = 60
MAX_FILE_CHARS = 30000

IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".codepilot_tests",
}

IGNORED_FILES = {
    "app.py",
    "main.py",
    "repository_reader.py",
    "project_mapper.py",
}

REPORT_NAME = "latest_agent_report.txt"


# ============================================================
# CLIENT AND FILE HELPERS
# ============================================================

def make_client():
    """Create the Groq API client."""

    if not API_KEY:
        raise RuntimeError(
            "GROQ_API_KEY was not found in the .env file."
        )

    return Groq(api_key=API_KEY)


def read_text(path):
    """Read a UTF-8 text file safely."""

    return path.read_text(
        encoding="utf-8",
        errors="replace",
    )


def check_syntax(code):
    """Return a syntax error message, or None if valid."""

    try:
        ast.parse(code)
        return None

    except SyntaxError as exc:
        return (
            f"Line {exc.lineno}: {exc.msg}"
        )


def is_ignored(path, root):
    """Check whether a path contains an ignored directory."""

    try:
        relative = path.resolve().relative_to(
            root.resolve()
        )

    except ValueError:
        return True

    return any(
        part in IGNORED_DIRS
        for part in relative.parts
    )


def find_python_files(root):
    """Find eligible Python files in the selected project."""

    found = []

    for path in root.rglob("*.py"):
        if not path.is_file():
            continue

        if is_ignored(path, root):
            continue

        if path.name in IGNORED_FILES:
            continue

        if path.name.startswith("."):
            continue

        if path.stem.endswith("_fixed"):
            continue

        if path.stem.startswith("test_"):
            continue

        found.append(path)

    return sorted(
        found,
        key=lambda path: str(path).lower(),
    )


def select_folder():
    """Select a project folder if no target was supplied."""

    try:
        import tkinter as tk
        from tkinter import filedialog

        window = tk.Tk()
        window.withdraw()
        window.attributes("-topmost", True)

        selected = filedialog.askdirectory(
            parent=window,
            title="Select Python project folder",
            mustexist=True,
        )

        window.destroy()

        if selected:
            return selected

    except Exception:
        pass

    return input(
        "Enter the full path of the Python project folder: "
    ).strip().strip('"')


# ============================================================
# AI RESPONSE PARSING
# ============================================================

def parse_json_response(response):
    """Extract a JSON object from the model response."""

    response = response.strip()

    # Handle JSON wrapped in Markdown fences.
    response = re.sub(
        r"^\s*```(?:json)?\s*",
        "",
        response,
        flags=re.IGNORECASE,
    )

    response = re.sub(
        r"\s*```\s*$",
        "",
        response,
    )

    try:
        result = json.loads(response)

        if isinstance(result, dict):
            return result

    except json.JSONDecodeError:
        pass

    # Try extracting the outermost JSON object.
    start = response.find("{")
    end = response.rfind("}")

    if start >= 0 and end > start:
        try:
            result = json.loads(
                response[start:end + 1]
            )

            if isinstance(result, dict):
                return result

        except json.JSONDecodeError:
            pass

    raise ValueError(
        "The AI response did not contain valid JSON. "
        "No corrected file was accepted."
    )


# ============================================================
# ASK GROQ TO REVIEW AND PROPOSE A FIX
# ============================================================

def ask_ai(client, filename, code, root, file_list):
    """Review a Python file and request a candidate correction."""

    file_names = "\n".join(
        str(path.relative_to(root))
        for path in file_list[:100]
    )

    prompt = f"""
You are CodePilot AI, a careful Python code reviewer.

Review the source file for genuine, evidence-supported bugs.

Rules:
1. Do not invent requirements.
2. Do not report style preferences as bugs.
3. Preserve existing behaviour unless it is clearly defective.
4. Do not remove unrelated functions.
5. Do not introduce unnecessary dependencies.
6. If a bug is uncertain, explain the uncertainty.
7. Return the complete corrected source code, not a fragment.
8. Do not modify the original file directly.
9. Generate regression tests for the candidate source.
10. Tests must import the module named candidate_module.
11. Do not claim tests passed unless their results are known.
12. Return only one valid JSON object.

Required JSON structure:
{{
  "summary": "Short explanation",
  "bugs": [
    {{
      "severity": "High, Medium, or Low",
      "location": "Function or line",
      "problem": "Description",
      "why_it_matters": "Impact",
      "recommended_fix": "Proposed correction"
    }}
  ],
  "corrected_code": "Complete Python source code",
  "regression_tests": "Complete Python unittest source",
  "testing_recommendations": "Additional test suggestions",
  "overall_status": "Review result"
}}

If no genuine bug is found, set corrected_code to an empty
string and explain this in the summary.

Selected project: {root.name}

Python files in the project:
{file_names}

File being reviewed: {filename}

Original source code:
```python
{code[:MAX_FILE_CHARS]}
```
"""

    response = client.chat.completions.create(
        model=MODEL,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a reliable Python debugging agent. "
                    "Return valid JSON only. Never claim a test "
                    "passed without an actual test result."
                ),
            },
            {
                "role": "user",
                "content": prompt,
            },
        ],
        temperature=0.1,
    )

    content = response.choices[0].message.content

    if not content:
        raise ValueError(
            "Groq returned an empty response."
        )

    return parse_json_response(content)


# ============================================================
# REGRESSION TEST VALIDATION
# ============================================================

def run_regression_tests(candidate_code, test_code):
    """
    Validate candidate syntax and run generated unittest tests
    in a temporary directory.

    Returns a dictionary containing the validation results.
    """

    syntax_error = check_syntax(candidate_code)

    if syntax_error:
        return {
            "syntax_passed": False,
            "tests_passed": False,
            "output": (
                "Candidate syntax validation failed: "
                + syntax_error
            ),
        }

    if not test_code or not test_code.strip():
        return {
            "syntax_passed": True,
            "tests_passed": False,
            "output": (
                "No regression tests were generated. "
                "The candidate was not accepted."
            ),
        }

    with tempfile.TemporaryDirectory(
        prefix="codepilot_tests_"
    ) as temp_name:

        temp_dir = Path(temp_name)

        module_path = temp_dir / "candidate_module.py"
        test_path = temp_dir / "test_candidate.py"

        module_path.write_text(
            candidate_code,
            encoding="utf-8",
        )

        test_path.write_text(
            test_code,
            encoding="utf-8",
        )

        # Confirm the generated test file is syntactically valid.
        test_syntax_error = check_syntax(test_code)

        if test_syntax_error:
            return {
                "syntax_passed": True,
                "tests_passed": False,
                "output": (
                    "Generated test syntax validation failed: "
                    + test_syntax_error
                ),
            }

        try:
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "-v",
                    "test_candidate",
                ],
                cwd=str(temp_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=TEST_TIMEOUT,
            )

            output = "\n".join(
                part
                for part in (
                    result.stdout,
                    result.stderr,
                )
                if part
            ).strip()

            return {
                "syntax_passed": True,
                "tests_passed": (
                    result.returncode == 0
                ),
                "output": (
                    output
                    or "Regression tests produced no output."
                ),
            }

        except subprocess.TimeoutExpired:
            return {
                "syntax_passed": True,
                "tests_passed": False,
                "output": (
                    "Regression tests timed out after "
                    f"{TEST_TIMEOUT} seconds."
                ),
            }

        except Exception as exc:
            return {
                "syntax_passed": True,
                "tests_passed": False,
                "output": (
                    f"Regression test error: "
                    f"{type(exc).__name__}: {exc}"
                ),
            }


# ============================================================
# REPORT GENERATION
# ============================================================

def write_report(root, report_text):
    """Replace the stable report instead of creating duplicates."""

    report_path = root / REPORT_NAME
    temp_path = root / (REPORT_NAME + ".tmp")

    temp_path.write_text(
        report_text,
        encoding="utf-8",
    )

    temp_path.replace(report_path)

    return report_path


def format_file_report(
    filename,
    review,
    validation=None,
):
    """Format one file's analysis results."""

    lines = [
        "=" * 72,
        f"FILE: {filename}",
        "=" * 72,
        "",
        "SUMMARY:",
        str(review.get("summary", "No summary provided.")),
        "",
        "BUGS FOUND:",
    ]

    bugs = review.get("bugs", [])

    if isinstance(bugs, list) and bugs:
        for index, bug in enumerate(bugs, start=1):
            if not isinstance(bug, dict):
                continue

            lines.extend([
                f"{index}. Severity: "
                f"{bug.get('severity', 'Unknown')}",
                f"   Location: "
                f"{bug.get('location', 'Unknown')}",
                f"   Problem: "
                f"{bug.get('problem', 'Not specified')}",
                f"   Why it matters: "
                f"{bug.get('why_it_matters', 'Not specified')}",
                f"   Recommended fix: "
                f"{bug.get('recommended_fix', 'Not specified')}",
                "",
            ])

    else:
        lines.append("No clear bug reported.")
        lines.append("")

    lines.extend([
        "TESTING RECOMMENDATIONS:",
        str(
            review.get(
                "testing_recommendations",
                "None provided.",
            )
        ),
        "",
        "OVERALL STATUS:",
        str(
            review.get(
                "overall_status",
                "Review completed.",
            )
        ),
        "",
    ])

    if validation is not None:
        lines.extend([
            "CANDIDATE SYNTAX VALIDATION: "
            + (
                "PASSED"
                if validation["syntax_passed"]
                else "FAILED"
            ),
            "CANDIDATE REGRESSION TESTS: "
            + (
                "PASSED"
                if validation["tests_passed"]
                else "FAILED"
            ),
            "VALIDATION OUTPUT:",
            validation["output"],
            "",
        ])

        if (
            validation["syntax_passed"]
            and validation["tests_passed"]
        ):
            lines.append(
                "FIX STATUS: Verified by generated tests"
            )

        else:
            lines.append(
                "FIX STATUS: Rejected"
            )

        lines.append("")

    return "\n".join(lines)


# ============================================================
# ANALYSE A SINGLE FILE
# ============================================================

def analyse_file(client, path, root, file_list):
    """Review a source file and accept only validated candidates."""

    original_code = read_text(path)
    relative = str(path.relative_to(root))

    print(f"\nReviewing: {relative}", flush=True)

    if len(original_code) > MAX_FILE_CHARS:
        print(
            f"WARNING: {relative} exceeds the AI review limit. "
            "Only the first portion will be reviewed.",
            flush=True,
        )

        review = {
            "summary": (
                "File exceeds the review limit. "
                "No candidate correction was generated."
            ),
            "bugs": [],
            "corrected_code": "",
            "regression_tests": "",
            "testing_recommendations": (
                "Review this large file in smaller modules."
            ),
            "overall_status": "Skipped due to file size",
        }

        return format_file_report(relative, review)

    try:
        review = ask_ai(
            client,
            relative,
            original_code,
            root,
            file_list,
        )

    except Exception as exc:
        print(
            f"AI review failed for {relative}: {exc}",
            flush=True,
        )

        return (
            f"FILE: {relative}\n"
            f"AI review failed: {type(exc).__name__}: {exc}\n"
        )

    candidate = review.get("corrected_code", "")

    if not isinstance(candidate, str):
        candidate = ""

    validation = None

    if candidate.strip():
        print(
            f"Validating candidate for {relative}...",
            flush=True,
        )

        validation = run_regression_tests(
            candidate,
            review.get("regression_tests", ""),
        )

        if (
            validation["syntax_passed"]
            and validation["tests_passed"]
        ):
            fixed_path = path.with_name(
                path.stem + "_fixed.py"
            )

            fixed_path.write_text(
                candidate,
                encoding="utf-8",
            )

            print(
                f"Validated corrected file saved: "
                f"{fixed_path.name}",
                flush=True,
            )

        else:
            print(
                f"Candidate rejected for {relative}.",
                flush=True,
            )

    return format_file_report(
        relative,
        review,
        validation,
    )


# ============================================================
# MAIN EXECUTION
# ============================================================

def main():
    """Run the CodePilot repository analysis."""

    print("=" * 64, flush=True)
    print("              CODEPILOT AI AGENT", flush=True)
    print("=" * 64, flush=True)

    target_value = os.getenv(
        "CODEPILOT_TARGET_DIR"
    )

    if target_value:
        root = Path(target_value).expanduser().resolve()
    else:
        selected = select_folder()

        if not selected:
            print("ERROR: No project folder selected.")
            return 1

        root = Path(selected).expanduser().resolve()

    if not root.is_dir():
        print(
            f"ERROR: Target project folder does not exist: {root}",
            flush=True,
        )
        return 1

    # Avoid analysing the CodePilot application itself accidentally.
    files = find_python_files(root)

    if not files:
        print(
            "ERROR: No eligible Python source files were found.",
            flush=True,
        )
        return 1

    print(f"Project: {root}", flush=True)
    print(f"Python files found: {len(files)}", flush=True)

    try:
        client = make_client()

    except Exception as exc:
        print(
            f"ERROR: Could not initialise Groq: {exc}",
            flush=True,
        )
        return 1

    report_sections = [
        "CODEPILOT AI - ANALYSIS REPORT",
        f"Project: {root}",
        f"Analysis date: {datetime.now().strftime('%d %b %Y, %I:%M:%S %p')}",
        f"Files discovered: {len(files)}",
        "",
    ]

    failures = 0

    for index, path in enumerate(files, start=1):
        print(
            f"\n[{index}/{len(files)}] "
            f"Analysing {path.relative_to(root)}",
            flush=True,
        )

        try:
            section = analyse_file(
                client,
                path,
                root,
                files,
            )

            report_sections.append(section)

        except Exception as exc:
            failures += 1

            message = (
                f"ERROR analysing {path.name}: "
                f"{type(exc).__name__}: {exc}"
            )

            print(message, flush=True)
            report_sections.append(message)

    report_sections.extend([
        "",
        "=" * 64,
        "FINAL SUMMARY",
        "=" * 64,
        f"Files discovered: {len(files)}",
        f"Files with processing errors: {failures}",
        "",
        "Note: A corrected file is saved only when its syntax "
        "and generated regression tests both pass.",
        "Passing generated tests does not guarantee that a fix "
        "is correct for every possible input.",
    ])

    try:
        report_path = write_report(
            root,
            "\n".join(report_sections),
        )

        print(
            f"\nReport saved: {report_path}",
            flush=True,
        )

    except Exception as exc:
        print(
            f"ERROR: Could not save report: {exc}",
            flush=True,
        )
        return 1

    print("\nAnalysis completed.", flush=True)

    return 1 if failures else 0


if __name__ == "__main__":
    try:
        sys.exit(main())

    except KeyboardInterrupt:
        print("\nAnalysis cancelled by user.", flush=True)
        sys.exit(1)

    except Exception as exc:
        print(
            f"\nFATAL ERROR: {type(exc).__name__}: {exc}",
            flush=True,
        )
        sys.exit(1)
