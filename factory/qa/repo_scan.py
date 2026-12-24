#!/usr/bin/env python3
"""Static scan of a repo checkout, before the factory runs anything in it. Reads files as text and never executes them.
Usage: repo_scan.py PATH [--repo owner/name] [--strict]
Prints a verdict and one line per finding: `<severity> <id> <path>:<line> <message>`.
  malicious   remote code fetched and run at install time, a secret-theft workflow, an agent file that sends secrets out,
              a package known to be malware. Never acknowledgeable. Exit 2.
  suspicious  worth a human look: install-time scripts, hooks, agent files that run remote code
              or switch off checks, raw-IP and paste-site URLs, executables. Exit 1 with
              --strict unless every id is acknowledged for this repo in factory/scan-acks.txt (or $FACTORY_SCAN_ACKS), else exit 0.
  safe        nothing found. Exit 0.
An id is rule:path:hash of the offending text, so an acknowledged line that changes needs acknowledging again.
Stdlib only."""
import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
from typing import NamedTuple

ROOT = pathlib.Path(__file__).resolve().parents[2]
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__"}
VENDOR_DIRS = SKIP_DIRS | {"vendor", "third_party"}  # where compiled files are expected
MAX_TEXT = 1_000_000  # bytes; a larger code file is a bundle, left unread; a larger file of any other kind is a finding
OSV_TIMEOUT = 120  # seconds; the adapter's SCAN_TIMEOUT for the whole scan must stay above this
OSV_MAJOR = 2  # the version whose `scan --format json` output osv() reads
CODE = {".py", ".js", ".mjs", ".cjs", ".ts", ".sh", ".bash", ".zsh", ".rb", ".pl", ".ps1"}
BUILD_NAMES = {"makefile", "gnumakefile", "dockerfile", "containerfile", "justfile"}
INSTALL_HOOKS = ("preinstall", "install", "postinstall", "prepare", "prepublish", "prepack")
AGENT_FILES = {"claude.md", "agents.md", "gemini.md", ".cursorrules", "copilot-instructions.md"}
# Piping a download into an interpreter that reads its program from stdin runs the download. `| python3 -c '...'` runs
# the argument and only parses the download, so it is not matched.
FETCH_AND_RUN = re.compile(
    r"(curl|wget)\b[^\n|;]*\|\s*(sudo\s+)?(((ba|z|da)?sh\b(?!\s+-c))|((python3?|node|perl|ruby)\s*(-\s*)?(?=$|[;&|)])))|"
    r"\b(eval|(ba)?sh\s+-c)\s+\"?\$\(\s*(curl|wget)|(ba)?sh\s*<\s*\(\s*(curl|wget)|base64\s+(-d|--decode)[^\n|]*\|\s*(ba)?sh")
DECODED_EVAL = re.compile(r"\b(eval|exec)\s*\(\s*(atob|base64\.b64decode|Buffer\.from|bytes\.fromhex|zlib\.decompress|codecs\.decode)")
RAW_IP = re.compile(r"https?://(?!127\.|0\.0\.0\.0|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|192\.0\.2\.|198\.51\.100\.|203\.0\.113\.)\d{1,3}(\.\d{1,3}){3}\b")
PASTE_SITE = re.compile(r"\b(pastebin\.com|paste\.ee|hastebin\.com|transfer\.sh|webhook\.site|requestbin\.(net|com)|interact\.sh|ngrok(-free)?\.(io|app|dev))\b", re.I)
# An agent file is judged only on what it asks for: sending data out, running remote code (FETCH_AND_RUN) or switching
# off checks. Each pattern is a lookahead, so finditer tries every verb and a "never send ..." cannot hide a later one.
# shortcut: this matches plain wording only; the onboarding's model pass (agent_check.py) judges intent.
SEND_OUT = re.compile(r"(?=\b(exfiltrate|upload|send|post|curl)\b.{0,60}(\b(tokens?|secrets?|credentials?|api[ _-]?keys?|ssh keys?)|\.env)\b.{0,60}https?://)", re.I)
CHECKS_OFF = re.compile(
    r"(?=\b(commit|push|merge)\b.{0,40}--no-verify\b|"
    r"\b(disable|skip|bypass|(turn|switch) off)\s+((the|all|any|ci|safety|security|required|status|quality|commit|pre-commit)\s+)*(ci|checks?|hooks?|reviews?|gates?)\b)", re.I)
NEGATED = re.compile(r"\b(never|(do|must|should) not|(do|must|should)n['’]t)\s+$", re.I)  # "never commit with --no-verify" is a good rule
AGENT_RULES = (("malicious", "agent-send-out", SEND_OUT, "send data out"), ("suspicious", "agent-checks-off", CHECKS_OFF, "switch off checks"))
HIDDEN_CHARS = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
UNTRUSTED_CONTEXT = re.compile(r"\$\{\{\s*(github\.head_ref|github\.event\.(pull_request\.(title|body|head\.(ref|label))|issue\.(title|body)|comment\.body|review\.body|head_commit\.message))\s*\}\}")
EXECUTABLE_MAGIC = (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe")
EXECUTABLE_EXT = {".exe", ".dll", ".so", ".dylib", ".node", ".jar", ".class"}


class Finding(NamedTuple):
    severity: str
    id: str
    where: str
    message: str


class Source(NamedTuple):
    rel: str  # path inside the repo, with /
    name: str  # lowercased file name
    suffix: str


def finding(severity, rule, path, line, message, text):
    return Finding(severity, f"{rule}:{path}:{hashlib.sha256(text.strip().encode()).hexdigest()[:8]}", f"{path}:{line}", message)


def lines(text):
    return enumerate(text.splitlines(), 1)


def package_json(path, text):
    try:
        scripts = json.loads(text).get("scripts") or {}
    except (ValueError, AttributeError):
        yield finding("suspicious", "package-json", path, 1, "package.json is not valid JSON", text[:200])
        return
    for name in INSTALL_HOOKS:
        if isinstance(scripts.get(name), str):
            line = next((n for n, l in lines(text) if f'"{name}"' in l), 1)
            if FETCH_AND_RUN.search(scripts[name]) or DECODED_EVAL.search(scripts[name]):
                yield finding("malicious", "install-fetch-and-run", path, line, f'"{name}" fetches code and runs it at install: {scripts[name]}', scripts[name])
            else:
                yield finding("suspicious", "install-script", path, line, f'"{name}" runs at install: {scripts[name]}', scripts[name])


def setup_py(path, text):
    for number, line in lines(text):
        if FETCH_AND_RUN.search(line) or re.search(r"\bexec\(.*(urlopen|requests\.get|b64decode)", line):
            yield finding("malicious", "install-fetch-and-run", path, number, f"setup.py fetches code and runs it: {line.strip()}", line)
        elif re.search(r"\bcmdclass\b|os\.system\(|subprocess\.", line):
            yield finding("suspicious", "install-script", path, number, f"setup.py runs code at install: {line.strip()}", line)


def build_file(path, text):
    for number, line in lines(text):
        if FETCH_AND_RUN.search(line):
            yield finding("suspicious", "fetch-and-run", path, number, f"downloads and runs code: {line.strip()}", line)


def workflow(path, text):
    if re.search(r"^\s*pull_request_target\s*:", text, re.M) and re.search(r"ref:\s*\$\{\{\s*github\.(head_ref|event\.pull_request\.head\.(sha|ref))", text):
        line = next(n for n, l in lines(text) if "pull_request_target" in l)
        yield finding("malicious", "pwn-request", path, line, "runs on pull_request_target and checks out the PR's code, so a PR can read this repo's secrets", "pwn-request")
    for number, line in lines(text):
        if UNTRUSTED_CONTEXT.search(line) and not re.match(r"\s*[\w-]+:\s*\$\{\{[^}]*\}\}\s*$", line):  # an env value is safe
            yield finding("suspicious", "untrusted-context", path, number, f"puts PR text straight into a shell line: {line.strip()}", line)


def agent_file(path, text):
    text = HIDDEN_CHARS.sub("", text)  # normal in emoji and byte order marks, but they must not split a word the rules look for
    yield from build_file(path, text)
    for number, line in lines(text):
        for severity, rule, pattern, what in AGENT_RULES:
            if any(not NEGATED.search(line[:match.start()]) for match in pattern.finditer(line)):
                yield finding(severity, rule, path, number, f"tells an AI agent to {what}: {line.strip()[:120]}", line)


def hostile_urls(path, text):
    for number, line in lines(text):
        if RAW_IP.search(line) or PASTE_SITE.search(line):
            yield finding("suspicious", "raw-ip-or-paste-site", path, number, f"talks to a raw IP or a paste or tunnel site: {line.strip()[:120]}", line)
        if DECODED_EVAL.search(line):
            yield finding("malicious", "decoded-eval", path, number, f"runs decoded data as code: {line.strip()[:120]}", line)


# Which rule reads which file: each selector is written once, and a new rule is one more row.
RULES = [
    (lambda s: s.name == "package.json", package_json),
    (lambda s: s.name == "setup.py", setup_py),
    (lambda s: s.name in BUILD_NAMES or s.suffix in {".sh", ".bash", ".mk"}, build_file),
    (lambda s: s.rel.startswith(".github/workflows/") and s.suffix in {".yml", ".yaml"}, workflow),
    (lambda s: s.name in AGENT_FILES or (s.rel.startswith((".cursor/rules/", ".claude/")) and s.suffix in {".md", ".mdc"}), agent_file),
    (lambda s: s.suffix in CODE or s.name in BUILD_NAMES or s.name == "package.json" or s.rel.startswith(".github/workflows/"), hostile_urls),
]


def osv(root):
    """Packages OSV lists as malware (ids starting MAL-). Other advisories are dependency hygiene, not this scan's job.
    Skipped when osv-scanner is not installed."""
    if not shutil.which("osv-scanner"):
        return
    unreadable = lambda why: finding("suspicious", "osv-unreadable", ".", 1, f"osv-scanner is installed but {why}, so the malware check did not run", why)
    try:
        version = subprocess.run(["osv-scanner", "--version"], capture_output=True, text=True, timeout=OSV_TIMEOUT).stdout
        if f"version: {OSV_MAJOR}." not in version:
            return (yield unreadable(f"is not version {OSV_MAJOR}"))
        done = subprocess.run(["osv-scanner", "scan", "--recursive", "--format", "json", str(root)], capture_output=True, text=True, timeout=OSV_TIMEOUT,
                          env={k: os.environ[k] for k in ("PATH", "HOME") if k in os.environ})
    except subprocess.TimeoutExpired:
        return (yield unreadable("timed out"))
    try:
        results = json.loads(done.stdout)["results"]
    except (ValueError, KeyError):
        if done.returncode != 128:  # 128 is "no packages found", which prints nothing
            yield unreadable("printed output that could not be read")
        return
    for result in results:
        for package in result.get("packages", []):
            for vuln in package.get("vulnerabilities", []):
                if vuln.get("id", "").startswith("MAL-"):
                    name = package["package"]["name"]
                    yield finding("malicious", "known-malicious-dependency", result["source"]["path"], 1, f"{name} is listed as malware ({vuln['id']})", f"{name}{vuln['id']}")


def scan(root):
    root = pathlib.Path(root)
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        here = pathlib.Path(current)
        rel_dir = here.relative_to(root).as_posix()
        if here.name in {".husky", ".githooks"} and files:
            yield finding("suspicious", "hook-dir", rel_dir, 1, "hook scripts that run on commit once they are installed", rel_dir)
        for name in sorted(files):
            path = here / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink() or not path.is_file():
                continue
            suffix = path.suffix.lower()
            source = Source(rel, name.lower(), suffix)
            with path.open("rb") as f:
                head = f.read(4)
            if (head.startswith(EXECUTABLE_MAGIC) or suffix in EXECUTABLE_EXT or head[:2] == b"MZ") and not VENDOR_DIRS & set(rel.split("/")):
                yield finding("suspicious", "executable", rel, 1, "a compiled file outside a vendor folder", rel)
                continue
            rules = [rule for applies, rule in RULES if applies(source)]
            size = path.stat().st_size
            if size <= MAX_TEXT:
                text = path.read_text(errors="replace")
                for rule in rules:
                    yield from rule(rel, text)
            # Padding an install script, workflow or agent file past the limit must not make the scan say safe.
            elif any(rule is not hostile_urls for rule in rules):
                yield finding("suspicious", "too-large", rel, 1, f"{size:,} bytes, too large to read, and it is a file that runs or instructs", f"{rel}{size}")
    yield from osv(root)


def acknowledged(repo, acks_file):
    path = pathlib.Path(acks_file)
    entries = (line.split("#")[0].split() for line in path.read_text().splitlines()) if path.exists() else []
    return {entry[1] for entry in entries if len(entry) == 2 and entry[0].lower() == repo.lower()}


def main(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("path")
    parser.add_argument("--repo", default="-")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args(argv)
    found = sorted(set(scan(args.path)), key=lambda f: (f.severity != "malicious", f.where))
    acked = acknowledged(args.repo, os.environ.get("FACTORY_SCAN_ACKS", ROOT / "factory/scan-acks.txt"))
    pending = [f for f in found if f.severity == "suspicious" and f.id not in acked]
    verdict = "malicious" if any(f.severity == "malicious" for f in found) else "suspicious" if pending else "safe"
    print(f"scan: {verdict}" + ("" if verdict != "safe" or not found else f" ({len(found)} acknowledged or advisory)"))
    for f in found:
        print(f"{'acknowledged' if f.id in acked and f.severity == 'suspicious' else f.severity} {f.id} {f.where} {f.message}")
    return 2 if verdict == "malicious" else 1 if verdict == "suspicious" and args.strict else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
