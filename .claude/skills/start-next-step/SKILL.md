---
name: start-next-step
description: Start the next Fairtake build step. Use when the user says "start next step" (or "start step N"): check for uncommitted work, switch to an up-to-date main, branch, and propose a plan without building anything.
---

# Start the next build step

1. **Uncommitted work.** Run `git status --short`. If anything is modified or untracked (other than ignored files), stop and ask the user what to do with it: commit it on its current branch, move it, or leave it. Do not switch branches until they answer.
2. **Update main.** `git switch main`, then `git pull`.
3. **Find the step.** Read `STATUS.md` for what is done. The next step comes from `Fairtake_app.md` §11 for the web app, or `Fairtake_pipelinev2.md` §10 for the pipeline. If the user named a step, use that one.
4. **Branch.** Create a branch named for what is being built: `app/<short-name>` or `pipeline/<short-name>` (`chore/<short-name>` for housekeeping).
5. **Plan.** Read the relevant spec sections and propose a draft plan: what will be built, files touched, tests that prove the step's acceptance criteria, and the riskiest part. Wait for approval before writing any code.

When the step is finished, update `STATUS.md` in the same commit as the work.
