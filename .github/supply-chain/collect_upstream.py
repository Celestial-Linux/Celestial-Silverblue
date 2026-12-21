#!/usr/bin/env python3
"""Gather the upstream history behind each pin update for the reviewer.

Reads the JSON that `update_deps.py --bumps` writes and, for every bump,
writes a directory under OUT/<owner>__<repo>/ with:

* range.md: the commit range, whether the old release is an ancestor of the
  new one (it is not when history was rewritten), for actions whether the
  pinned SHA is the commit the tag points at, the authors and the release
  notes published in the range;
* files.txt: `git diff --stat` for the whole range;
* chunk-NNN.patch: the commits of the range, oldest first, limited to the
  code that ships and the build and CI files; a commit too large for one
  file is split into parts (by file, then by line) instead of truncated;
* aux-NNN.patch: the same commits limited to tests, docs, styles and
  translations, which make up most of a typical diff but rarely reach the
  installed package (tests still run in CI, so they get a lighter scan);
* lockfiles.diff: the net change to lockfiles over the range;
* rpm-diff.md (upstream RPMs only): a diff of the old and new RPM's
  scriptlets, file list with modes and owners, and requirements.

OUT/INDEX.md lists all of it. The reviewer hands each chunk to a subagent,
so the chunk size bounds what one subagent reads.

The workflow runs this with the GitHub token so the API calls are not rate
limited; the clones go to a temporary directory and are not kept. Nothing
from the cloned repositories is executed.

    collect_upstream.py BUMPS_JSON OUT
"""

import difflib
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

API = "https://api.github.com"
USER_AGENT = "celestial-linux-upstream-collector"
# Ranges longer than this are not split into chunks; the reviewer flags them.
MAX_COMMITS = 2000
CHUNK_COMMITS = 40
# Upper bound for one chunk file, about what a subagent can read in full.
CHUNK_BYTES = 250_000
LOCKFILE_DIFF_BYTES = 300_000
LOCKFILES = (
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
    "bun.lock", "bun.lockb", "Cargo.lock", "go.sum", "flake.lock",
    "poetry.lock", "uv.lock", "Pipfile.lock", "Gemfile.lock", "composer.lock",
)
AUX_GLOBS = (
    "**/test/**", "**/tests/**", "**/__tests__/**", "**/*.test.*", "**/*.spec.*",
    "**/docs/**", "**/*.md", "**/*.css", "**/locales/**", "**/i18n/**", "**/po/**",
)
LOCK_PATHSPECS = [f":(glob)**/{name}" for name in LOCKFILES]
AUX_PATHSPECS = [f":(glob){g}" for g in AUX_GLOBS]
MAIN_PATHSPECS = [".", *(f":(exclude,glob)**/{name}" for name in LOCKFILES),
                  *(f":(exclude,glob){g}" for g in AUX_GLOBS)]


def fetch(url, accept="application/vnd.github+json"):
    headers = {"User-Agent": USER_AGENT, "Accept": accept}
    token = os.environ.get("GITHUB_TOKEN")
    if token and url.startswith(API):
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=300) as resp:
        return resp.read()


def git(repo, *args, check=True):
    # Hooks and config from a cloned repository never run: the clone is bare
    # and only read with plumbing-style commands.
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, errors="replace", check=check).stdout


def commit_of(repo, ref):
    out = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"],
                         capture_output=True, text=True)
    return out.stdout.strip() or None


def cap(text, limit, what):
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n\n[TRUNCATED: {what} is {len(text)} bytes, only the first {limit} are shown]\n"


def show(repo, commits, pathspecs):
    return git(repo, "show", "--no-color", "--format=fuller", "--stat=200", "--patch",
               *commits, "--", *pathspecs)


def split_text(text, limit):
    """Split text at line boundaries into pieces of at most `limit` bytes (a
    single longer line becomes its own piece)."""
    pieces, current = [], ""
    for line in text.splitlines(keepends=True):
        if current and len(current) + len(line) > limit:
            pieces.append(current)
            current = ""
        current += line
    return pieces + [current] if current else pieces


def commit_parts(repo, commit, pathspecs):
    """Yield (label, text) parts of one commit, each under CHUNK_BYTES. The
    commit is split between files, and a file whose diff alone is too big
    is split between lines; every part repeats the commit header."""
    header = git(repo, "show", "--no-color", "--format=fuller", "--stat=200", "--no-patch",
                 commit, "--", *pathspecs)
    names = git(repo, "show", "--format=", "--name-only", commit, "--", *pathspecs).split("\n")
    budget = CHUNK_BYTES - len(header) - 1000
    groups, current, size = [], [], 0
    for name in filter(None, names):
        diff = git(repo, "show", "--no-color", "--format=", "--patch", commit, "--", f":(literal){name}")
        if len(diff) > budget:
            pieces = split_text(diff, budget)
            groups += [[(f"{name}, piece {i}/{len(pieces)}", piece)] for i, piece in enumerate(pieces, 1)]
            continue
        if current and size + len(diff) > budget:
            groups.append(current)
            current, size = [], 0
        current.append((name, diff))
        size += len(diff)
    if current:
        groups.append(current)
    for i, group in enumerate(groups, 1):
        label = f"part {i}/{len(groups)} of commit {commit[:12]}"
        files = ", ".join(name for name, _ in group)
        yield label, (f"{header}\n[{label.upper()}: {files}]\n\n" + "".join(d for _, d in group))


def write_chunks(repo, commits, dest, prefix, pathspecs):
    """Write the commits, limited to pathspecs, as files under CHUNK_BYTES.

    Groups that are too large are halved down to single commits, and a
    single commit that is still too large is written as several parts, so
    nothing is left out. Returns (file name, description) pairs."""
    files = []

    def write(text, description):
        path = dest / f"{prefix}-{len(files) + 1:03d}.patch"
        path.write_text(text)
        files.append((path.name, description))

    def emit(group):
        text = show(repo, group, pathspecs)
        if len(text) <= CHUNK_BYTES:
            write(text, f"{len(group)} commit(s)")
        elif len(group) > 1:
            half = len(group) // 2
            emit(group[:half])
            emit(group[half:])
        else:
            for label, part in commit_parts(repo, group[0], pathspecs):
                write(part, label)

    for i in range(0, len(commits), CHUNK_COMMITS):
        emit(commits[i:i + CHUNK_COMMITS])
    return files


def release_notes(repo_name, old_tag, new_tag):
    """Release notes for every release after old_tag up to new_tag."""
    try:
        releases = json.loads(fetch(f"{API}/repos/{repo_name}/releases?per_page=100"))
    except Exception as exc:
        return f"Could not list releases: {exc}\n"
    by_tag = {r["tag_name"]: r for r in releases}
    old, new = by_tag.get(old_tag), by_tag.get(new_tag)
    if not new:
        return f"No release found for {new_tag}.\n"
    start = old["published_at"] if old else ""
    picked = [r for r in releases
              if start < r["published_at"] <= new["published_at"] and not r["draft"]]
    out = []
    for r in sorted(picked, key=lambda r: r["published_at"]):
        assets = ", ".join(a["name"] for a in r.get("assets", []))
        out.append(f"### {r['tag_name']} ({r['published_at']}, by {r['author']['login']})\n\n"
                   f"Assets: {assets or 'none'}\n\n{(r.get('body') or '').strip()}\n")
    return "\n".join(out) or "No releases in this range.\n"


def rpm_facts(path):
    q = lambda *a: subprocess.run(["rpm", "-qp", "--nosignature", *a, str(path)],
                                  capture_output=True, text=True, errors="replace").stdout
    return {
        "Scriptlets and triggers": q("--scripts", "--triggers", "--filetriggers"),
        "Files (mode, owner, path)": q("--qf", "[%{FILEMODES:perms} %{FILEUSERNAME}:%{FILEGROUPNAME} %{FILENAMES}\n]"),
        "Requires": "\n".join(sorted(set(q("-R").splitlines()))) + "\n",
        "Provides": "\n".join(sorted(set(q("--provides").splitlines()))) + "\n",
        "Signature and header": q("--qf", "%{NAME} %{EVR} %{ARCH}\nsignature: %|RSAHEADER?{%{RSAHEADER:pgpsig}}:{none}|\nbuildhost: %{BUILDHOST}\nbuildtime: %{BUILDTIME:date}\n"),
    }


def rpm_diff(bump, tmp):
    sections = [f"# RPM diff: {bump['old_url'].rsplit('/', 1)[-1]} -> {bump['new_url'].rsplit('/', 1)[-1]}\n"]
    facts = []
    for which in ("old", "new"):
        path = Path(tmp, f"{which}.rpm")
        path.write_bytes(fetch(bump[f"{which}_url"], accept="application/octet-stream"))
        facts.append(rpm_facts(path))
    for key in facts[0]:
        diff = "".join(difflib.unified_diff(facts[0][key].splitlines(True), facts[1][key].splitlines(True),
                                            f"old/{key}", f"new/{key}"))
        sections.append(f"## {key}\n\n```diff\n{cap(diff, 120_000, key) or '(unchanged)'}\n```\n")
    sections.append("## Full scriptlets of the new RPM\n\n```\n"
                    + cap(facts[1]["Scriptlets and triggers"], 120_000, "the scriptlets") + "\n```\n")
    return "\n".join(sections)


def collect(bump, out, tmp):
    repo_name = bump["repo"]
    dest = out / repo_name.replace("/", "__")
    dest.mkdir(parents=True, exist_ok=True)
    clone = Path(tmp, repo_name.replace("/", "__") + ".git")
    if not clone.exists():
        subprocess.run(["git", "clone", "--bare", "--quiet", f"https://github.com/{repo_name}.git", str(clone)],
                       check=True)
    old_ref = bump.get("old_tag") or bump.get("old_ref")
    old, new = commit_of(clone, old_ref), commit_of(clone, bump["new_tag"])
    lines = [f"# {repo_name}: {old_ref} -> {bump['new_tag']}\n"]
    index = [f"## {repo_name} ({bump['kind']}): {old_ref} -> {bump['new_tag']}\n"]
    if bump["kind"] == "action":
        ok = new == bump["new_sha"]
        lines.append(f"- Pinned commit `{bump['new_sha']}` {'is' if ok else '**is not**'} "
                     f"the commit tag `{bump['new_tag']}` points at (`{new}`).")
    if not old or not new:
        lines.append(f"- **Could not resolve** {'old ref ' + old_ref if not old else 'new tag ' + bump['new_tag']} "
                     "in the upstream repository.")
        (dest / "range.md").write_text("\n".join(lines) + "\n")
        index.append(f"- **Range unavailable**; see `{dest.name}/range.md`.\n")
        return "\n".join(index)
    ancestor = subprocess.run(["git", "-C", str(clone), "merge-base", "--is-ancestor", old, new]).returncode == 0
    commits = git(clone, "rev-list", "--reverse", "--no-merges", f"{old}..{new}").split()
    main_commits = git(clone, "rev-list", "--reverse", "--no-merges", f"{old}..{new}", "--", *MAIN_PATHSPECS).split()
    aux_commits = git(clone, "rev-list", "--reverse", "--no-merges", f"{old}..{new}", "--", *AUX_PATHSPECS).split()
    merges = git(clone, "rev-list", "--count", "--merges", f"{old}..{new}").strip()
    lines += [
        f"- Old: `{old}`, new: `{new}`.",
        f"- The old release {'is' if ancestor else '**is not**'} an ancestor of the new one"
        + ("." if ancestor else ": history between them was rewritten or the tags are on unrelated branches."),
        f"- {len(commits)} non-merge commits and {merges} merges.",
        "\n## Authors (non-merge commits)\n",
        "```\n" + git(clone, "shortlog", "-sne", "--no-merges", f"{old}..{new}") + "```",
        "\n## Release notes in the range\n",
        release_notes(repo_name, bump.get("old_tag") or "", bump["new_tag"]),
    ]
    (dest / "files.txt").write_text(git(clone, "diff", "--stat=200", old, new))
    lock = git(clone, "diff", "--no-color", old, new, "--", *LOCK_PATHSPECS)
    if lock:
        (dest / "lockfiles.diff").write_text(cap(lock, LOCKFILE_DIFF_BYTES, "the lockfile diff"))
    index.append(f"- `{dest.name}/range.md`, `{dest.name}/files.txt`"
                 + (f", `{dest.name}/lockfiles.diff`" if lock else "")
                 + f"; {len(commits)} commits.")
    if len(commits) > MAX_COMMITS:
        lines.append(f"\n**The range has more than {MAX_COMMITS} commits and was not split into chunks.**")
        index.append(f"- **Too large to review: {len(commits)} commits, no chunks written.**")
    else:
        for prefix, group, specs in (("chunk", main_commits, MAIN_PATHSPECS), ("aux", aux_commits, AUX_PATHSPECS)):
            for name, description in write_chunks(clone, group, dest, prefix, specs):
                index.append(f"- `{dest.name}/{name}`: {description}")
    if bump["kind"] == "rpm":
        try:
            (dest / "rpm-diff.md").write_text(rpm_diff(bump, tmp))
            index.append(f"- `{dest.name}/rpm-diff.md`: old and new RPM compared")
        except Exception as exc:
            index.append(f"- **Could not compare the RPMs**: {exc}")
    (dest / "range.md").write_text("\n".join(lines) + "\n")
    return "\n".join(index) + "\n"


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__.rsplit("\n\n", 1)[-1])
    bumps = json.loads(Path(sys.argv[1]).read_text())
    out = Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    index = ["# Upstream history behind the pin updates\n"]
    with tempfile.TemporaryDirectory() as tmp:
        for bump in bumps:
            try:
                index.append(collect(bump, out, tmp))
            except Exception as exc:
                index.append(f"## {bump['repo']}\n- **Collection failed**: {exc}\n")
    if not bumps:
        index.append("No pin updates in this run.\n")
    (out / "INDEX.md").write_text("\n".join(index))
    print((out / "INDEX.md").read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
