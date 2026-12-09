# Branches

This folder is its own git repository (Will, 2026-11-29: "we should be using version control").

| Branch | Holds | Rule |
|---|---|---|
| `main` | what runs in production | Only moves when something is deployed. Every deploy gets a local tag `deployed-YYYY-MM-DD[-n]` whose message records the installer's sha256. |
| `dev` | work that is finished and tested, not yet deployed | Feature branches merge here (`git merge --no-ff`) once the suites pass. |
| `feature/<name>` | one piece of work | Cut from `dev`. Small commits. Never deployed from a feature branch. |

Deploy: merge `dev` into `main`, run the suites, `tools/sync-skill.sh --check`, `tools/make-installer.sh`, push the installer to the LXC, tag `main`.
Roll back: check out the previous `deployed-*` tag, rebuild the installer, redeploy.

Never commit: `.env`, tokens, the Lofty key, anything under `pi/agent-*`, `dist/` (generated).

## The public repo
`origin` is `William-Brush/declankify-lxc` on GitHub, and it is **public**. It holds clean snapshots of `main` only: never the
branches, the `deployed-*` tags or the working history, whose files and commit messages name the client and the infrastructure.
The full history lives only in this local repo (a bundle backup is in the project notes).

- Publish with `tools/publish-public.sh [REF] [MESSAGE]`: it greps the tree against a deny-list kept outside the repo, then pushes
  one new commit with that tree on top of the public `main`.
- Plain `git push` is refused by a local `pre-push` hook (`.git/hooks/pre-push`; set it up again on a fresh clone).
- Tags stay local. Rollback uses the local `deployed-*` tags.
- In files and tests use `example-realty`, `EX-` memo ids, `555` numbers, placeholder hosts and the test lead (Test Testerson).
