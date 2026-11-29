# Branches

This folder is its own git repository (Will, 2026-11-29: "we should be using version control").

| Branch | Holds | Rule |
|---|---|---|
| `main` | what runs on CT110 | Only moves when something is deployed. Every deploy gets a tag `deployed-YYYY-MM-DD[-n]` whose message records the installer's sha256. |
| `dev` | work that is finished and tested, not yet deployed | Feature branches merge here (`git merge --no-ff`) once the suites pass. |
| `feature/<name>` | one piece of work | Cut from `dev`. Small commits. Never deployed from a feature branch. |

Deploy: merge `dev` into `main`, run the suites, `./make-installer.sh`, push the installer to CT110, tag `main`.
Roll back: check out the previous `deployed-*` tag, rebuild the installer, redeploy.

Never commit: `.env`, tokens, the Lofty key, anything under `pi/agent-*`, `dist/` (generated).

Remote: `origin` is a PRIVATE GitHub repository, `William-Brush/declankify-lxc` (created 2026-11-29). Keep it private: the files name LAN
addresses, hostnames and the test lead, and the tests carry a throwaway RSA key. Push `main`, `dev`, feature branches and the `deployed-*` tags
(`git push origin <branch>`, `git push origin --tags`). `main` and the tags are pushed when a deploy is tagged.
