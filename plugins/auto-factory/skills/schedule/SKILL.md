---
name: schedule
description: Plan the user's own open Jira tickets of this factory's project over the next days and, once they agree, work through the plan with the software factory - each ticket and each review in a background session, questions brought here one at a time, the next ticket when one is merged. Only when the user types /auto-factory:schedule with a time (3d, 1w), with night, done <KEYS> or stop, or with nothing to go on with the saved plan.
argument-hint: [<3d|5d|1w|2w> | night | done <KEYS> | stop]
model: sonnet
disable-model-invocation: true
---

# The schedule

Arguments: `$ARGUMENTS`

This command is the software factory's plan of the user's tickets, and what carries it out. Its rules are the factory's own,
kept in the folder of the code command, so that there is one version of each.

1. The code command's folder is the one next to this one named `code` (installed with install.sh as personal skills:
   `auto-factory-code`). The files there name it with the variable CLAUDE_SKILL_DIR, written with a dollar sign and braces:
   it is the path of this folder with its last part changed from `schedule` to `code` (or from `auto-factory-schedule` to
   `auto-factory-code`). Write it that way, without `..`, so that fx runs as `python3 <that folder>/fx`, the command the
   factory's permission rules allow.
2. In that folder's `SKILL.md` read **Where things live** and **Ground rules**, to their end, and no more: the rest is for a
   session that drives jobs, which this one does not.
3. Read the whole of `plan.md` there and follow it with the arguments `$ARGUMENTS`. It says when to read `coordinate.md`.
