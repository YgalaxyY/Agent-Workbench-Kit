"""Reproduce a real Typer/Click upgrade using the upstream tutorial script and pinned wheels."""
import argparse
from hashlib import sha256
from importlib.metadata import distributions
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import urlopen


SOURCE_URL = "https://raw.githubusercontent.com/fastapi/typer/0.15.3/docs_src/commands/arguments/tutorial001.py"
SOURCE_SHA256 = "1c43a31035478df1345460b8b889e94d4aa9e1a5bd39913e8cd251eeabb41ace"
VERSIONS = {"baseline": ("0.15.3", "8.1.8"), "click-upgrade": ("0.15.3", "8.2.0"), "typer-upgrade": ("0.16.0", "8.2.0")}
OTHER = ("rich==14.0.0", "shellingham==1.5.4", "typing-extensions==4.13.2",
         "markdown-it-py==3.0.0", "mdurl==0.1.2", "pygments==2.19.1", "colorama==0.4.6")
BOOTSTRAP = (
    "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
    "script=sys.argv.pop(1); sys.argv[0]='tutorial001.py'; runpy.run_path(script,run_name='__main__')"
)
CONTRACT = (
    ("root-help", ["--help"], 0),
    ("create-help", ["create", "--help"], 0),
    ("delete-help", ["delete", "--help"], 0),
    ("child-help-after-arg", ["create", "Alice", "--help"], 0),
    ("root-help-before-command", ["--help", "create"], 0),
    ("create", ["create", "Alice"], 0),
    ("delete", ["delete", "Bob"], 0),
    ("create-unicode", ["create", "Zoë"], 0),
    ("delete-dash-name", ["delete", "--", "-Bob"], 0),
    ("create-spaces", ["create", "Alice Green"], 0),
    ("delete-unicode", ["delete", "Денис"], 0),
    ("missing-create-arg", ["create"], 2),
    ("missing-delete-arg", ["delete"], 2),
    ("unexpected-create-arg", ["create", "Alice", "Bob"], 2),
    ("unexpected-delete-arg", ["delete", "Alice", "Bob"], 2),
    ("unknown-root-command", ["rename"], 2),
    ("unknown-root-option", ["--bogus"], 2),
    ("unknown-create-option", ["create", "--bogus"], 2),
    ("unknown-delete-option", ["delete", "--bogus"], 2),
    ("missing-after-option-stop", ["create", "--"], 2),
    ("missing-command", [], 2),
)
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def install(work, wheels=None):
    work.mkdir(parents=True, exist_ok=True)
    app = work/"tutorial001.py"
    if not app.exists():
        with urlopen(SOURCE_URL, timeout=20) as response:
            source = response.read(4097)
        if sha256(source).hexdigest() != SOURCE_SHA256:
            raise ValueError("The upstream tutorial does not match the pinned source")
        app.write_bytes(source)
    for label, (typer, click) in VERSIONS.items():
        target = work/label
        if target.exists():
            raise SystemExit(f"Use a fresh directory for installation: {target}")
        index = ["--index-url", "https://pypi.org/simple"] if wheels is None else ["--no-index", "--find-links", str(wheels)]
        command = [sys.executable, "-m", "pip", "--isolated", "--disable-pip-version-check", "install",
                   "--target", str(target), "--only-binary", ":all:", "--no-deps", "-q", *index,
                   f"typer=={typer}", f"click=={click}", *OTHER]
        subprocess.run(command, check=True, timeout=150)


def observation(work, label, command, args, expected):
    run = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", BOOTSTRAP,
                          str(work/label), str(work/"tutorial001.py"), *args],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
                         errors="replace", timeout=15)
    stdout, stderr = [ANSI.sub("", output) for output in (run.stdout, run.stderr)]
    exception = next((line.strip() for line in reversed(stderr.splitlines()) if line.startswith("TypeError:")), None)
    if exception:
        diagnostic = exception
    elif stdout:
        diagnostic = next((line.strip() for line in stdout.splitlines() if line.strip()), "")
    else:
        diagnostic = next((line.strip() for line in stderr.splitlines() if line.strip()), "")
    return {
        "build": label, "case": command, "args": args, "expected_exit": expected,
        "exit": run.returncode, "type_error": exception is not None,
        "stdout_usage": "Usage:" in stdout, "stderr_usage": "Usage:" in stderr, "diagnostic": diagnostic,
    }


def run(work):
    source = (work/"tutorial001.py").read_bytes()
    if sha256(source).hexdigest() != SOURCE_SHA256:
        raise ValueError("The local tutorial differs from the upstream source")
    dependencies = {}
    records = []
    for label, (typer, click) in VERSIONS.items():
        versions = {item.metadata["Name"].lower(): item.version for item in distributions(path=[str(work/label)])}
        if versions.get("typer") != typer or versions.get("click") != click:
            raise ValueError(f"Unexpected installed versions for {label}: {versions}")
        dependencies[label] = versions
        records.extend(observation(work, label, *case) for case in CONTRACT)
    return {
        "source": {"url": SOURCE_URL, "sha256": sha256(source).hexdigest()},
        "python": sys.version.split()[0], "platform": sys.platform,
        "dependencies": dependencies, "records": records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--wheels", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.install:
        install(args.work.resolve(), args.wheels)
    report = run(args.work.resolve())
    with args.out.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
