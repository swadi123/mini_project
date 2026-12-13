
import os
import sys
import re
import shutil
import hashlib
import tempfile
import subprocess
import queue
import threading
import time
from pathlib import Path
from datetime import datetime

import streamlit as st


# ============================================================
# CODEPILOT AI - STREAMLIT WEB INTERFACE i am trying git
# Compatible with the existing main.py
# ============================================================

PROJECT_DIR = Path(__file__).resolve().parent
MAIN_FILE = PROJECT_DIR / "main.py"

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

MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_UPLOAD_FILES = 1000


# ============================================================
# PAGE CONFIGURATION AND STYLING
# ============================================================

st.set_page_config(
    page_title="CodePilot AI",
    page_icon="🤖",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .stApp {
        background-color: #0b1120;
        color: #e5e7eb;
    }

    [data-testid="stSidebar"] {
        background-color: #111827;
        border-right: 1px solid #29374d;
    }

    .block-container {
        max-width: 1450px;
        padding-top: 2rem;
        padding-bottom: 3rem;
    }

    .hero-title {
        font-size: 36px;
        font-weight: 800;
        color: #f8fafc;
        margin-bottom: 4px;
    }

    .hero-subtitle {
        color: #94a3b8;
        font-size: 15px;
        margin-bottom: 28px;
    }

    .section-title {
        font-size: 22px;
        font-weight: 700;
        color: #f8fafc;
        margin-top: 24px;
        margin-bottom: 12px;
    }

    .metric-card {
        background: #141e30;
        border: 1px solid #29374d;
        border-radius: 14px;
        padding: 20px;
        min-height: 115px;
    }

    .metric-label {
        color: #94a3b8;
        font-size: 14px;
    }

    .metric-value {
        color: #f8fafc;
        font-size: 26px;
        font-weight: 750;
        margin-top: 10px;
        overflow-wrap: anywhere;
    }

    .brand-card {
        background: #141e30;
        border: 1px solid #29374d;
        border-radius: 14px;
        padding: 20px;
        margin-bottom: 20px;
    }

    div.stButton > button {
        background: #2563eb;
        color: white;
        border: none;
        border-radius: 9px;
        min-height: 44px;
        font-weight: 650;
    }

    div.stButton > button:hover {
        background: #1d4ed8;
        color: white;
    }

    [data-testid="stMetric"] {
        background: #141e30;
        border: 1px solid #29374d;
        border-radius: 12px;
        padding: 14px;
    }

    code {
        overflow-wrap: anywhere;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ============================================================
# SESSION STATE
# ============================================================

DEFAULT_STATE = {
    "agent_output": "",
    "agent_success": None,
    "last_run": None,
    "last_folder": None,
    "upload_dir": None,
    "upload_signature": None,
}

for key, value in DEFAULT_STATE.items():
    if key not in st.session_state:
        st.session_state[key] = value


# ============================================================
# FILE AND FOLDER HELPERS
# ============================================================

def is_ignored(relative_path):
    """Check whether a relative path contains an ignored directory."""
    return any(
        part in IGNORED_DIRS
        for part in relative_path.parts
    )


def relative_name(path, root):
    """Return a readable relative path."""
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def read_text(path):
    """Read a text file without crashing on encoding issues."""
    try:
        return path.read_text(
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, ValueError):
        return ""


def python_files(folder):
    """Find Python source files suitable for the repository explorer."""
    if folder is None or not folder.is_dir():
        return []

    results = []

    try:
        for path in folder.rglob("*.py"):
            if not path.is_file():
                continue

            relative = path.relative_to(folder)

            if is_ignored(relative):
                continue

            if path.name.startswith("."):
                continue

            if path.stem.endswith("_fixed"):
                continue

            if path.stem.startswith("test_"):
                continue

            if path.name in {
                "main.py",
                "app.py",
                "repository_reader.py",
                "project_mapper.py",
            }:
                continue

            results.append(path)

    except OSError:
        return []

    return sorted(
        results,
        key=lambda path: str(path).lower(),
    )


def fixed_python_files(folder):
    """Find generated corrected Python files."""
    if folder is None or not folder.is_dir():
        return []

    results = []

    try:
        for path in folder.rglob("*_fixed.py"):
            if not path.is_file():
                continue

            relative = path.relative_to(folder)

            if is_ignored(relative):
                continue

            results.append(path)

    except OSError:
        return []

    return sorted(
        results,
        key=lambda path: str(path).lower(),
    )


def original_for_fixed(fixed_path):
    """Find the likely original corresponding to a *_fixed.py file."""
    original_stem = fixed_path.stem[:-6]

    return fixed_path.with_name(
        original_stem + ".py"
    )


def latest_report(folder):
    """Read the single stable report generated by main.py."""
    if folder is None or not folder.is_dir():
        return None

    report = folder / "latest_agent_report.txt"

    if report.is_file():
        return report

    return None


def discover_project_folders():
    """List the application root and project subfolders with Python code."""
    folders = []

    if python_files(PROJECT_DIR):
        folders.append(PROJECT_DIR)

    try:
        for folder in PROJECT_DIR.iterdir():
            if not folder.is_dir():
                continue

            if folder.name.startswith("."):
                continue

            if folder.name in IGNORED_DIRS:
                continue

            if python_files(folder):
                folders.append(folder)

    except OSError:
        pass

    return sorted(
        folders,
        key=lambda path: str(path).lower(),
    )


# ============================================================
# PROJECT FOLDER UPLOAD
# ============================================================

def save_uploaded_project(uploaded_files):
    """
    Copy uploaded project files into a temporary directory.
    Preserve relative subfolder paths where supplied by Streamlit.
    """

    if not uploaded_files:
        return None

    if len(uploaded_files) > MAX_UPLOAD_FILES:
        st.error(
            f"Too many files. The maximum is {MAX_UPLOAD_FILES}."
        )
        return None

    digest = hashlib.sha256()
    total_bytes = 0

    for uploaded_file in uploaded_files:
        data = uploaded_file.getvalue()
        total_bytes += len(data)

        if total_bytes > MAX_UPLOAD_BYTES:
            st.error(
                "The uploaded project exceeds the 100 MB limit."
            )
            return None

        digest.update(
            uploaded_file.name.encode("utf-8")
        )
        digest.update(data)

    signature = digest.hexdigest()
    previous_dir = st.session_state.get("upload_dir")

    if (
        st.session_state.get("upload_signature") == signature
        and previous_dir
        and Path(previous_dir).is_dir()
    ):
        return Path(previous_dir)

    upload_root = Path(
        tempfile.mkdtemp(
            prefix="codepilot_upload_"
        )
    ).resolve()

    saved_count = 0

    try:
        for uploaded_file in uploaded_files:
            filename = uploaded_file.name.replace("\\", "/")
            relative = Path(filename)

            # Reject unsafe or absolute paths.
            if (
                relative.is_absolute()
                or ".." in relative.parts
                or not relative.parts
            ):
                continue

            if is_ignored(relative):
                continue

            destination = (
                upload_root / relative
            ).resolve()

            # Ensure the destination stays inside the upload directory.
            try:
                destination.relative_to(upload_root)
            except ValueError:
                continue

            destination.parent.mkdir(
                parents=True,
                exist_ok=True,
            )

            destination.write_bytes(
                uploaded_file.getvalue()
            )

            saved_count += 1

        if saved_count == 0:
            shutil.rmtree(
                upload_root,
                ignore_errors=True,
            )

            st.error(
                "No eligible files could be saved from the upload."
            )
            return None

        if previous_dir:
            shutil.rmtree(
                previous_dir,
                ignore_errors=True,
            )

        st.session_state.upload_dir = str(upload_root)
        st.session_state.upload_signature = signature

        return upload_root

    except Exception as exc:
        shutil.rmtree(
            upload_root,
            ignore_errors=True,
        )

        st.error(
            f"Could not save uploaded project: {exc}"
        )
        return None


# ============================================================
# RUN THE AI AGENT WITH LIVE OUTPUT
# ============================================================

def run_agent(folder, output_area=None):
    """
    Run main.py with the selected folder passed through the environment.
    Stream stdout and stderr into the Streamlit page while it runs.
    """

    if not MAIN_FILE.is_file():
        return {
            "success": False,
            "output": (
                "ERROR: main.py was not found at:\n"
                f"{MAIN_FILE}"
            ),
        }

    if folder is None or not folder.is_dir():
        return {
            "success": False,
            "output": "ERROR: Select a valid project folder.",
        }

    environment = os.environ.copy()

    environment["CODEPILOT_TARGET_DIR"] = str(
        folder.resolve()
    )

    process = None
    output_lines = []
    output_queue = queue.Queue()

    try:
        process = subprocess.Popen(
            [
                sys.executable,
                "-u",
                str(MAIN_FILE),
            ],
            cwd=str(PROJECT_DIR),
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )

        def read_output():
            try:
                if process.stdout is not None:
                    for line in process.stdout:
                        output_queue.put(line)

            except Exception as exc:
                output_queue.put(
                    f"\n[Output reader error: {exc}]\n"
                )

            finally:
                output_queue.put(None)

        reader = threading.Thread(
            target=read_output,
            daemon=True,
        )

        reader.start()

        start_time = time.monotonic()
        reader_finished = False
        timed_out = False

        while True:
            try:
                line = output_queue.get(timeout=0.2)

                if line is None:
                    reader_finished = True
                else:
                    output_lines.append(line)

            except queue.Empty:
                pass

            # Show recent output while the agent is running.
            if output_area is not None:
                current_output = "".join(output_lines[-250:])

                if current_output:
                    output_area.code(
                        current_output,
                        language="text",
                    )

            # Stop the process if it exceeds 10 minutes.
            if time.monotonic() - start_time > 600:
                timed_out = True

                process.kill()
                process.wait()

                output_lines.append(
                    "\nERROR: Analysis timed out after 10 minutes.\n"
                )
                break

            if (
                process.poll() is not None
                and reader_finished
            ):
                break

        reader.join(timeout=2)

        output = "".join(output_lines).strip()

        if not output:
            output = (
                "The agent returned no terminal output."
            )

        if timed_out:
            success = False
        else:
            success = process.returncode == 0

        return {
            "success": success,
            "output": output,
        }

    except Exception as exc:
        if (
            process is not None
            and process.poll() is None
        ):
            process.kill()
            process.wait()

        return {
            "success": False,
            "output": (
                "Could not start the AI agent:\n"
                f"{type(exc).__name__}: {exc}"
            ),
        }


# ============================================================
# VALIDATION STATUS
# ============================================================

def extract_status(report_text):
    """Extract statuses only when the report explicitly confirms them."""

    report_text = report_text or ""

    syntax_passed = bool(
        re.search(
            r"candidate syntax validation:\s*passed",
            report_text,
            re.IGNORECASE,
        )
    )

    tests_passed = bool(
        re.search(
            r"candidate regression tests:\s*passed",
            report_text,
            re.IGNORECASE,
        )
    )

    verified_fix = bool(
        re.search(
            r"fix status:\s*verified by generated tests",
            report_text,
            re.IGNORECASE,
        )
    )

    rejected_fix = bool(
        re.search(
            r"fix status:\s*rejected",
            report_text,
            re.IGNORECASE,
        )
    )

    return {
        "syntax": (
            "Passed"
            if syntax_passed
            else "Not confirmed"
        ),
        "tests": (
            "Passed"
            if tests_passed
            else "Not confirmed"
        ),
        "fix": (
            "Verified by tests"
            if verified_fix
            else (
                "Rejected"
                if rejected_fix
                else "Not confirmed"
            )
        ),
    }


# ============================================================
# REPORT DISPLAY AND DOWNLOAD
# ============================================================

def render_report(folder, key_prefix):
    """Display the latest report and offer a download."""

    report = latest_report(folder)

    if report is None:
        st.info(
            "No latest report exists for this folder yet. "
            "Click Run Analysis to generate one."
        )
        return

    report_text = read_text(report)

    if not report_text.strip():
        st.warning(
            "The report exists, but it is empty or unreadable."
        )
        return

    try:
        modified_time = datetime.fromtimestamp(
            report.stat().st_mtime
        ).strftime("%d %b %Y, %I:%M %p")

        st.caption(
            f"{report.name} · Last updated {modified_time}"
        )

    except OSError:
        pass

    status = extract_status(report_text)

    col1, col2, col3 = st.columns(3)

    with col1:
        st.metric(
            "Fix Status",
            status["fix"],
        )

    with col2:
        st.metric(
            "Candidate Syntax",
            status["syntax"],
        )

    with col3:
        st.metric(
            "Regression Tests",
            status["tests"],
        )

    with st.expander(
        "View complete analysis report",
        expanded=True,
    ):
        st.text_area(
            "Latest Agent Report",
            value=report_text,
            height=420,
            disabled=True,
            key=f"{key_prefix}_report_view",
        )

    st.download_button(
        "⬇ Download Latest Report",
        data=report_text,
        file_name="latest_agent_report.txt",
        mime="text/plain",
        key=f"{key_prefix}_report_download",
        use_container_width=True,
    )


# ============================================================
# CORRECTED CODE DISPLAY AND DOWNLOAD
# ============================================================

def render_fixed_code(folder, key_prefix):
    """Show corrected source code, compare it, and download it."""

    st.markdown(
        '<div class="section-title">Corrected Code</div>',
        unsafe_allow_html=True,
    )

    fixed_files = fixed_python_files(folder)

    if not fixed_files:
        st.info(
            "No *_fixed.py files were found. Run Analysis first. "
            "A corrected file is saved only when candidate syntax "
            "and generated regression tests pass."
        )
        return

    st.success(
        f"Found {len(fixed_files)} corrected Python file(s)."
    )

    selected_fixed = st.selectbox(
        "Select corrected file",
        options=fixed_files,
        format_func=lambda path: relative_name(
            path,
            folder,
        ),
        key=f"{key_prefix}_fixed_selector",
    )

    fixed_code = read_text(selected_fixed)

    original_path = original_for_fixed(
        selected_fixed
    )

    original_exists = original_path.is_file()

    if original_exists:
        st.caption(
            "Original: "
            + relative_name(original_path, folder)
        )

    st.caption(
        "Corrected: "
        + relative_name(selected_fixed, folder)
    )

    compare = st.checkbox(
        "Compare original and corrected code",
        value=False,
        key=f"{key_prefix}_compare",
        disabled=not original_exists,
    )

    if compare and original_exists:
        original_code = read_text(original_path)

        left, right = st.columns(2)

        with left:
            st.markdown("**Original Code**")

            st.code(
                original_code,
                language="python",
                line_numbers=True,
            )

        with right:
            st.markdown("**Corrected Code**")

            st.code(
                fixed_code,
                language="python",
                line_numbers=True,
            )

    with st.expander(
        "View corrected source code",
        expanded=not compare,
    ):
        st.code(
            fixed_code,
            language="python",
            line_numbers=True,
        )

    st.download_button(
        "⬇ Download Corrected Python File",
        data=fixed_code,
        file_name=selected_fixed.name,
        mime="text/x-python",
        key=f"{key_prefix}_fixed_download",
        use_container_width=True,
    )

    st.caption(
        "The corrected version is saved as a separate file. "
        "The original Python source is not overwritten."
    )


# ============================================================
# SIDEBAR AND PROJECT SELECTION
# ============================================================

with st.sidebar:
    st.markdown("## 🤖 CodePilot AI")
    st.caption("AI-Powered Python Coding Agent")

    st.divider()

    page = st.radio(
        "NAVIGATION",
        [
            "Dashboard",
            "Repository Explorer",
            "Latest Report",
        ],
    )

    st.divider()

    st.markdown("### Agent Status")

    if MAIN_FILE.is_file():
        st.success("main.py detected")
    else:
        st.error("main.py not found")

    st.caption("AI provider: Groq")
    st.caption("Model: openai/gpt-oss-120b")

    st.divider()

    st.markdown("### Analysis Target")

    source_type = st.radio(
        "Choose project source",
        [
            "Existing folder",
            "Upload project folder",
        ],
        key="source_type",
    )

    TARGET_FOLDER = None

    if source_type == "Existing folder":
        folders = discover_project_folders()

        if folders:
            folder_labels = [
                (
                    "Project root"
                    if folder.resolve() == PROJECT_DIR.resolve()
                    else str(
                        folder.relative_to(PROJECT_DIR)
                    )
                )
                for folder in folders
            ]

            selected_index = 0

            previous_folder = st.session_state.get(
                "last_folder"
            )

            if previous_folder:
                for index, folder in enumerate(folders):
                    if str(folder.resolve()) == previous_folder:
                        selected_index = index
                        break

            selected_label = st.selectbox(
                "Select a local project",
                options=folder_labels,
                index=selected_index,
            )

            selected_folder_index = folder_labels.index(
                selected_label
            )

            TARGET_FOLDER = folders[
                selected_folder_index
            ].resolve()

        else:
            st.warning(
                "No project folders containing eligible Python "
                "files were found."
            )

    else:
        st.caption(
            "Upload the project files while preserving their "
            "folder structure."
        )

        try:
            uploaded_files = st.file_uploader(
                "Upload project directory",
                type=None,
                accept_multiple_files="directory",
                help=(
                    "Select a directory using the folder-upload "
                    "control if your browser supports it."
                ),
                key="project_directory_upload",
            )

            if uploaded_files:
                TARGET_FOLDER = save_uploaded_project(
                    uploaded_files
                )

        except Exception as exc:
            st.error(
                "Directory upload is not available in this "
                "Streamlit version or browser."
            )

            st.caption(
                "Try updating Streamlit and restarting the app."
            )

            st.caption(str(exc))

        if TARGET_FOLDER:
            st.success("Project uploaded successfully.")

            st.caption(
                f"{len(python_files(TARGET_FOLDER))} "
                "eligible Python file(s)"
            )

        else:
            st.info(
                "Select a project directory to begin."
            )

    # Ensure local targets stay inside the project root.
    # Uploaded targets must be the temporary directory created above.
    if TARGET_FOLDER is not None:
        TARGET_FOLDER = TARGET_FOLDER.resolve()

        uploaded_dir = st.session_state.get(
            "upload_dir"
        )

        is_uploaded_target = (
            uploaded_dir is not None
            and TARGET_FOLDER == Path(uploaded_dir).resolve()
        )

        try:
            TARGET_FOLDER.relative_to(
                PROJECT_DIR.resolve()
            )

            is_local_target = True

        except ValueError:
            is_local_target = False

        if not is_local_target and not is_uploaded_target:
            st.error(
                "The selected target is not an allowed project folder."
            )

            TARGET_FOLDER = None


# ============================================================
# DASHBOARD
# ============================================================

if page == "Dashboard":

    st.markdown(
        '<div class="hero-title">Code Analysis Dashboard</div>',
        unsafe_allow_html=True,
    )

    st.markdown(
        '<div class="hero-subtitle">'
        "Detect bugs, generate proposed corrections, validate fixes, "
        "and view or download corrected Python files."
        "</div>",
        unsafe_allow_html=True,
    )

    if TARGET_FOLDER is None:
        st.info(
            "Choose a project folder or upload one using the sidebar."
        )
        st.stop()

    files = python_files(TARGET_FOLDER)
    report = latest_report(TARGET_FOLDER)
    fixed_files = fixed_python_files(TARGET_FOLDER)

    col1, col2, col3 = st.columns(3)

    with col1:
        st.markdown(
            '<div class="metric-card">'
            '<div class="metric-label">Python Source Files</div>'
            f'<div class="metric-value">{len(files)}</div>'
            '</div>',
            unsafe_allow_html=True,
        )

    with col2:
        report_status = (
            "Available"
            if report
            else "Not generated"
        )

        st.markdown(
            '<div class="metric-card">'
            '<div class="metric-label">Latest Report</div>'
            f'<div class="metric-value">{report_status}</div>'
            '</div>',
            unsafe_allow_html=True,
        )

    with col3:
        st.markdown(
            '<div class="metric-card">'
            '<div class="metric-label">Corrected Files</div>'
            f'<div class="metric-value">{len(fixed_files)}</div>'
            '</div>',
            unsafe_allow_html=True,
        )

    st.markdown(
        '<div class="section-title">Selected Repository</div>',
        unsafe_allow_html=True,
    )

    st.code(
        str(TARGET_FOLDER),
        language="text",
    )

    with st.expander(
        "Explore source files",
        expanded=False,
    ):
        if files:
            for path in files:
                st.write(
                    "📄 "
                    + relative_name(path, TARGET_FOLDER)
                )
        else:
            st.info(
                "No eligible Python source files were found."
            )

    st.markdown(
        '<div class="section-title">Run AI Analysis</div>',
        unsafe_allow_html=True,
    )

    st.write(
        "The agent reviews your Python files, proposes corrections, "
        "checks syntax, generates regression tests, and saves a "
        "separate corrected file only when validation passes."
    )

    if st.button(
        "▶ Run Analysis",
        type="primary",
        use_container_width=True,
        key="run_agent_button",
    ):
        if not files:
            st.warning(
                "No eligible Python source files were found."
            )

        elif not MAIN_FILE.is_file():
            st.error(
                f"main.py was not found: {MAIN_FILE}"
            )

        else:
            st.session_state.agent_output = ""
            st.session_state.agent_success = None

            st.markdown("### Live Execution Output")

            output_area = st.empty()

            try:
                with st.spinner(
                    "CodePilot AI is analysing your project. "
                    "Live output will appear below..."
                ):
                    result = run_agent(
                        TARGET_FOLDER,
                        output_area,
                    )

                st.session_state.agent_output = result["output"]

                st.session_state.agent_success = result["success"]

                st.session_state.last_run = datetime.now().strftime(
                    "%d %b %Y, %I:%M:%S %p"
                )

                st.session_state.last_folder = str(
                    TARGET_FOLDER.resolve()
                )

                if result["success"]:
                    st.success(
                        "The agent finished running. Check the report "
                        "for individual file and validation results."
                    )
                else:
                    st.error(
                        "The agent process did not finish successfully. "
                        "Check the execution output below."
                    )

                output_area.code(
                    result["output"],
                    language="text",
                )

            except Exception as exc:
                st.error(
                    f"Analysis failed: {type(exc).__name__}: {exc}"
                )

    if (
        st.session_state.last_folder
        == str(TARGET_FOLDER.resolve())
    ):
        if st.session_state.last_run:
            st.caption(
                f"Last run: {st.session_state.last_run}"
            )

        with st.expander("Execution Details"):
            st.code(
                st.session_state.agent_output
                or "No execution output available.",
                language="text",
            )

    st.markdown(
        '<div class="section-title">Latest Report</div>',
        unsafe_allow_html=True,
    )

    render_report(
        TARGET_FOLDER,
        "dashboard",
    )

    render_fixed_code(
        TARGET_FOLDER,
        "dashboard",
    )


# ============================================================
# REPOSITORY EXPLORER
# ============================================================

elif page == "Repository Explorer":

    st.title("Repository Explorer")

    if TARGET_FOLDER is None:
        st.info(
            "Choose a project folder using the sidebar."
        )
        st.stop()

    st.write(
        f"**Project:** `{TARGET_FOLDER.name}`"
    )

    files = python_files(TARGET_FOLDER)

    if not files:
        st.warning(
            "No eligible Python source files were found."
        )

    else:
        selected_file = st.selectbox(
            "Select a Python source file",
            options=files,
            format_func=lambda path: relative_name(
                path,
                TARGET_FOLDER,
            ),
            key="explorer_source_file",
        )

        st.caption(
            f"File path: {selected_file}"
        )

        source = read_text(selected_file)

        st.code(
            source,
            language="python",
            line_numbers=True,
        )

        st.download_button(
            "Download Original Source",
            data=source,
            file_name=selected_file.name,
            mime="text/x-python",
            key="explorer_original_download",
        )

    render_fixed_code(
        TARGET_FOLDER,
        "explorer",
    )


# ============================================================
# LATEST REPORT PAGE
# ============================================================

elif page == "Latest Report":

    st.title("Latest Analysis Report")

    if TARGET_FOLDER is None:
        st.info(
            "Choose a project folder using the sidebar."
        )
        st.stop()

    st.write(
        f"**Project:** `{TARGET_FOLDER.name}`"
    )

    render_report(
        TARGET_FOLDER,
        "latest_report_page",
    )

    render_fixed_code(
        TARGET_FOLDER,
        "latest_report_page",
    )


# ============================================================
# FOOTER
# ============================================================

st.divider()

st.caption(
    "CodePilot AI | AI-Powered Python Code Analysis"
)
