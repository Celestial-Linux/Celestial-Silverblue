# Supply-chain audit

The images install packages from sources outside Fedora: COPR projects, vendor
repos (Tailscale, Gemfury), upstream release RPMs and Anthropic's Claude
Desktop `.deb`. This directory tracks what those sources currently publish so
that any change is reviewed before it is accepted.

## Guardrails in the build

- Every third-party repo is a `.repo` file in `files/dnf/` with an
  `includepkgs=` allowlist, so a repo can only provide the packages listed
  there. Without it, a COPR could ship a newer build of a Fedora package such
  as `openssh` or `glibc` and dnf would install it. COPRs are not enabled
  with the `copr:` key of the dnf module, because `dnf copr enable` also adds
  the project's external runtime-dependency repos with `gpgcheck=0`.
- Dependencies that come from other COPRs (quickshell, gpu-screen-recorder)
  get their own signed `.repo` file instead.
- Upstream RPMs are listed in `files/scripts/external-rpms.txt` with their
  SHA-256, and `install_external_rpms.sh` refuses any file that does not match.
- Claude Desktop is built into an RPM during the image build, from
  `files/scripts/claude-desktop/`. Its license rules out hosting it on COPR.
  The official `.deb` is pinned by SHA-256 in `source.txt`, and
  `install_claude_desktop.sh` refuses a file that does not match. The
  `.deb`'s maintainer scripts are not run.
- Each image ships `/usr/share/celestial-linux/package-manifest.tsv`, listing
  every installed package and the repo it came from.

## The lock

`lock.json` is the last reviewed state. `audit.py check` compares the current
state against it and reports, for each repo: setting or signing-key changes,
COPR project changes (external repos, runtime dependencies, the git URL or
ref each package is built from), new, removed, upgraded or rebuilt packages,
and for each new or changed RPM its scriptlets, setuid/setgid files, file
capabilities and files outside `/usr`. It also confirms that upstream release
assets still match their pinned hashes, reports newer releases and inspects
newly pinned RPMs the same way.

Some changes are critical and always go to a maintainer, whatever the review
says: a signing key that changed, COPR `additional_repos` or
`runtime_dependencies` that changed, a package built from a different
repository or spec, and an upstream file that no longer matches its pin.
`audit.py check --findings` writes them to a JSON file.

`audit.py` needs dnf5, so run it in a Fedora container:

```bash
podman run --rm --security-opt label=disable -v "$PWD":/repo -w /repo \
  registry.fedoraproject.org/fedora:latest \
  bash -c 'dnf -yq install python3 && python3 .github/supply-chain/audit.py check'
```

## Pinned dependencies

`update_deps.py` moves the pins this repo controls to their latest releases:
the upstream RPMs in `files/scripts/external-rpms.txt` (recomputing each
SHA-256 and checking it against the digest GitHub publishes), the Claude
Desktop `.deb` (checked against Anthropic's apt index) and every action
in `.github/workflows/`, pinned to a commit SHA with the tag as a comment.
Releases younger than three days are skipped, except for the packages listed
in `NO_COOLDOWN` in `update_deps.py` (Claude Desktop, because new models can
require its latest version). Fedora, COPR and vendor repos (ChatGPT, Tailscale)
are not pinned: the build installs whatever they publish, and the audit tracks
them.

## Daily run

`.github/workflows/supply-chain.yml` runs every day at 04:00 UTC, two hours
before the image build:

1. It runs `update_deps.py`, then `audit.py check`, and turns the result
   (pin updates plus the new lock) into a single patch. If nothing changed,
   the run ends there.
2. For every pin update, `collect_upstream.py` clones the upstream project
   and writes the commit range as patch files: `chunk-*.patch` for code that
   ships and build or CI files, `aux-*.patch` for tests, docs and styles,
   plus the lockfile diff, release notes, tag and ancestry checks and, for
   upstream RPMs, a diff of the old and new RPM.
3. Claude reviews the patch and the audit report in a read-only job, using
   `review-prompt.md`. It hands each chunk to a subagent defined in
   `agents/` (`commit-reviewer` on Sonnet for shipped code,
   `commit-skimmer` on Haiku for the rest) and decides from their reports.
   No agent can run commands; they read files and fetch public pages. The
   result is a verdict: `approve` or `flag`.
4. If the verdict is `approve`, there are no critical findings and no review
   issue is open, the workflow commits the patch to `main` and pushes it.
   Changes to `files/` start the image build.
5. Otherwise it pushes the commit to `supply-chain/pending` and opens (or
   updates) an issue labelled `supply-chain` with the critical findings, the
   review and the report. Closing the issue as completed pushes that commit
   to `main`. Closing it as not planned leaves `main` alone; the next run
   proposes the same change again until its cause is fixed (the package or
   source dropped, or the pin reverted).

A run whose review fails or returns no verdict fails, so a silent run always
means the change was reviewed and committed, or that nothing changed. While an
issue is open the run skips the review if the proposal is identical to the one
in the issue.

The workflow needs two repository secrets: `CLAUDE_CODE_OAUTH_TOKEN` for the
review (create it with `claude setup-token`) and `AUTOMATION_TOKEN`, a
fine-grained personal access token for this repository with Contents and
Workflows write access. `GITHUB_TOKEN` cannot push changes to workflow files,
and its pushes do not start other workflows.

## Adding a source

When adding a package from a new source, add the repo file with an
`includepkgs=` allowlist, reference it from a recipe, and run
`audit.py update` so the new source starts from a reviewed state. If the
vendor ships its signing key only inside its RPM, put the key under
`files/system/etc/pki/rpm-gpg/`, point `gpgkey=` at it with a `file:///etc/...`
URL, and copy it into the image before the dnf module that uses the repo
(see `recipes/common/packages-extra.yml`). The audit reads such keys from
`files/system/`.
