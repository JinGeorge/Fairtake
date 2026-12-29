---
name: start-next-step
description: Start the next Fairtake build step. Use when the user says "start next step" (or "start step N"): check for uncommitted work, switch to an up-to-date dev branch, and propose a plan without building anything.
---

# Start the next build step

1. **Uncommitted work.** Run `git status --short`. If anything is modified or untracked (other than ignored files), stop and ask the user what to do with it: commit it on its current branch, move it, or leave it. Do not switch branches until they answer.
2. **Use the `dev` branch.** `git fetch`, then `git switch dev` (create it from an up-to-date main if it doesn't exist). If main has commits that `dev` lacks, bring them in with `git merge --ff-only origin/main`; if that is refused, ask the user before merging.
3. **Find the step.** Read "Now and next" at the top of `STATUS.md`, then that item in its Roadmap. If the user named a step, use that one. The build lists in `Fairtake_app.md` §11 and `Fairtake_pipelinev2.md` §10 are finished; don't take the next step from them. Check `git log` too: if the step is already merged, tell the user `STATUS.md` is out of date before going on.
4. **Commits and PRs.** Each step is one commit on `dev`. Suggest a PR to main only when a stage in the `STATUS.md` Roadmap is finished, or for something urgent.
5. **Plan.** Read the relevant spec sections and propose a draft plan: what will be built, files touched, tests that prove the step's acceptance criteria, and the riskiest part. Wait for approval before writing any code.

When the step is finished, update `STATUS.md` in the same commit as the work: add it to Done, mark it done in the Roadmap, and rewrite "Now and next" for the step after it (why, what to do, what is needed from the user, done when), so a new chat can start from it alone.
