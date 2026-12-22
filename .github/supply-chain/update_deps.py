#!/usr/bin/env python3
"""Move pinned dependencies to their latest upstream releases.

Three kinds of pins are updated in place in the working tree:

* files/scripts/external-rpms.txt: each GitHub release asset is replaced by
  the matching asset of the latest release, with its SHA-256 recomputed from
  the downloaded file (and checked against the digest GitHub publishes, when
  there is one);
* files/scripts/claude-desktop/source.txt: the newest Claude Desktop .deb in
  Anthropic's apt repository, checked against the SHA-256 in its index;
* `uses:` lines in .github/workflows/*.yml: every action is pinned to the
  commit of its latest release, written as `owner/repo@<sha> # <tag>`.

Releases younger than --cooldown days are skipped, so a release that is
pulled or replaced shortly after publication never gets pinned. Packages in
NO_COOLDOWN are exempt. Fedora, COPR and vendor repositories are not pinned
here: the build always installs their latest packages, and audit.py tracks
them.

The script only edits files. The supply-chain workflow reviews the result
together with the audit report and commits it.

    update_deps.py [--cooldown DAYS] [--summary updates.md] [--bumps bumps.json]

--bumps writes each update from GitHub as a JSON object (repo, old and new
tag, URLs or commit) for collect_upstream.py, which gathers the upstream
history the reviewer reads. Claude Desktop has no public history to gather.

Exit status is 0 whether or not anything changed; read the summary (empty
when nothing changed) or `git diff` to tell. Set GITHUB_TOKEN to raise the
GitHub API rate limit.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXTERNAL_RPMS = ROOT / "files" / "scripts" / "external-rpms.txt"
CLAUDE_DESKTOP = ROOT / "files" / "scripts" / "claude-desktop" / "source.txt"
CLAUDE_APT = "https://downloads.claude.ai/claude-desktop/apt/stable"
WORKFLOWS = ROOT / ".github" / "workflows"
API = "https://api.github.com"
USER_AGENT = "celestial-linux-dependency-updater"
RELEASE_URL = re.compile(r"https://github\.com/([^/]+/[^/]+)/releases/download/([^/]+)/([^/\s]+)$")
# `uses: owner/repo[/path]@ref` with an optional `# tag` comment. Local
# actions (./) and docker:// images do not match.
USES = re.compile(
    r"^(?P<lead>\s*(?:-\s+)?uses:\s*)(?P<repo>[\w.-]+/[\w.-]+)(?P<path>/[^@\s]*)?@(?P<ref>[^\s#]+)"
    r"(?P<comment>\s*#\s*(?P<tag>\S+))?\s*$"
)
SHA = re.compile(r"^[0-9a-f]{40}$")
# Packages pinned as soon as they are released: "claude-desktop" or the
# "owner/repo" of a GitHub project.
NO_COOLDOWN = {
    "claude-desktop",  # new models can require the latest version
}
# Every update made in this run, for --bumps.
BUMPS = []


def fetch(url, accept="application/vnd.github+json"):
    headers = {"User-Agent": USER_AGENT, "Accept": accept}
    token = os.environ.get("GITHUB_TOKEN")
    if token and url.startswith(API):
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def fetch_json(url):
    return json.loads(fetch(url))


def too_young(name, published, cooldown):
    return name not in NO_COOLDOWN and datetime.now(timezone.utc) - published < cooldown


def latest_release(repo, cooldown):
    """Return the latest non-prerelease release of `repo` that is at least
    `cooldown` old (any age if `repo` is in NO_COOLDOWN), or None if there is
    none or it is too young."""
    try:
        release = fetch_json(f"{API}/repos/{repo}/releases/latest")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:  # the repo publishes tags but no releases
            return None
        raise
    published = datetime.fromisoformat(release["published_at"].replace("Z", "+00:00"))
    if too_young(repo, published, cooldown):
        print(f"{repo}: {release['tag_name']} is younger than the cooldown, skipping")
        return None
    return release


def tag_commit(repo, tag):
    """Resolve a tag to the commit it points at, following annotated tags."""
    obj = fetch_json(f"{API}/repos/{repo}/git/ref/tags/{tag}")["object"]
    while obj["type"] == "tag":
        obj = fetch_json(obj["url"])["object"]
    return obj["sha"]


def bare_version(tag):
    return tag[1:] if re.match(r"^v\d", tag) else tag


def update_external_rpms(cooldown):
    changes, out = [], []
    for line in EXTERNAL_RPMS.read_text().splitlines():
        fields = line.split()
        m = RELEASE_URL.match(fields[1]) if len(fields) == 2 and not line.startswith("#") else None
        if not m:
            out.append(line)
            continue
        repo, tag, asset = m.groups()
        release = latest_release(repo, cooldown)
        if not release or release["tag_name"] == tag:
            out.append(line)
            continue
        new_tag = release["tag_name"]
        # Asset names embed the version (musicpresence-2.3.6-linux-x86_64.rpm),
        # so the matching asset of the new release is the same name with the
        # version swapped.
        wanted = asset.replace(bare_version(tag), bare_version(new_tag))
        match = next((a for a in release["assets"] if a["name"] == wanted), None)
        if match is None or wanted == asset:
            print(f"{repo}: no asset named {wanted} in {new_tag}, keeping {tag}", file=sys.stderr)
            out.append(line)
            continue
        url = match["browser_download_url"]
        sha = hashlib.sha256(fetch(url, accept="application/octet-stream")).hexdigest()
        published = (match.get("digest") or "").removeprefix("sha256:")
        if published and published != sha:
            sys.exit(f"{url}: downloaded SHA-256 {sha} differs from the published digest {published}")
        out.append(f"{sha} {url}")
        BUMPS.append({"kind": "rpm", "repo": repo, "old_tag": tag, "new_tag": new_tag,
                      "old_url": fields[1], "new_url": url})
        changes.append(f"- `{asset}`: {tag} -> {new_tag} ({release['html_url']})")
    EXTERNAL_RPMS.write_text("\n".join(out) + "\n")
    return changes


def last_modified(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="HEAD")
    with urllib.request.urlopen(req, timeout=120) as resp:
        return parsedate_to_datetime(resp.headers["Last-Modified"])


def version_key(version):
    return tuple(int(n) for n in version.split("."))


def update_claude_desktop(cooldown):
    """Pin the newest Claude Desktop release that is at least `cooldown` old, or
    the newest of all while it is in NO_COOLDOWN.

    The apt index has no dates, so the age of a release is the Last-Modified
    time of its .deb."""
    text = CLAUDE_DESKTOP.read_text()
    pin = next(line for line in text.splitlines() if line and not line.startswith("#"))
    old_version = pin.rsplit("/", 1)[-1].split("_")[1]
    index = fetch(f"{CLAUDE_APT}/dists/stable/main/binary-amd64/Packages", accept="*/*").decode()
    releases = {}
    for stanza in index.split("\n\n"):
        fields = dict(re.findall(r"^([\w-]+): (.*)$", stanza, re.M))
        if fields.get("Package") == "claude-desktop" and re.fullmatch(r"\d+(\.\d+)*", fields["Version"]):
            releases[fields["Version"]] = fields
    for version in sorted(releases, key=version_key, reverse=True):
        if version_key(version) <= version_key(old_version):
            break
        url = f"{CLAUDE_APT}/{releases[version]['Filename']}"
        if too_young("claude-desktop", last_modified(url), cooldown):
            print(f"claude-desktop: {version} is younger than the cooldown, skipping")
            continue
        sha = hashlib.sha256(fetch(url, accept="*/*")).hexdigest()
        if sha != releases[version]["SHA256"]:
            sys.exit(f"{url}: downloaded SHA-256 {sha} differs from the apt index")
        CLAUDE_DESKTOP.write_text(text.replace(pin, f"{sha} {url}"))
        return [f"- `claude-desktop`: {old_version} -> {version} ({url})"]
    return []


def update_actions(cooldown):
    changes, resolved = [], {}
    for workflow in sorted(WORKFLOWS.glob("*.y*ml")):
        lines = workflow.read_text().splitlines(keepends=True)
        for i, line in enumerate(lines):
            m = USES.match(line.rstrip("\n"))
            if not m:
                continue
            repo, ref = m["repo"], m["ref"]
            current = m["tag"] if SHA.match(ref) else ref
            if repo not in resolved:
                release = latest_release(repo, cooldown)
                resolved[repo] = (release["tag_name"], tag_commit(repo, release["tag_name"])) if release else None
            if not resolved[repo]:
                continue
            new_tag, new_sha = resolved[repo]
            if ref == new_sha and current == new_tag:
                continue
            lines[i] = f"{m['lead']}{repo}{m['path'] or ''}@{new_sha} # {new_tag}\n"
            bump = {"kind": "action", "repo": repo, "old_ref": ref, "old_tag": current,
                    "new_tag": new_tag, "new_sha": new_sha}
            if bump not in BUMPS:
                BUMPS.append(bump)
            changes.append(f"- `{repo}` in `{workflow.name}`: {current or ref} -> {new_tag} (`{new_sha}`)")
        workflow.write_text("".join(lines))
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cooldown", type=float, default=3, help="minimum release age in days (default 3)")
    parser.add_argument("--summary", type=Path, help="write a markdown list of the updates here")
    parser.add_argument("--bumps", type=Path, help="write the updates as JSON here")
    args = parser.parse_args()
    cooldown = timedelta(days=args.cooldown)

    rpm_changes = update_external_rpms(cooldown)
    claude_changes = update_claude_desktop(cooldown)
    action_changes = update_actions(cooldown)
    summary = []
    if rpm_changes:
        summary += ["### Upstream RPMs", *rpm_changes, ""]
    if claude_changes:
        summary += ["### Claude Desktop", *claude_changes, ""]
    if action_changes:
        summary += ["### GitHub Actions", *action_changes, ""]
    text = "\n".join(summary)
    if args.summary:
        args.summary.write_text(text)
    if args.bumps:
        args.bumps.write_text(json.dumps(BUMPS, indent=2) + "\n")
    print(text or "All pins are up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
