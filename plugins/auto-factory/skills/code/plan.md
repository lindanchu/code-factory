### `/auto-factory:schedule [<time> | done <KEYS> | stop]`

The user's day-to-day command: it finds their tickets, plans them, and works through the plan. They answer questions and
merge; they do not type `/auto-factory:code` or `/auto-factory:review` for it. `${CLAUDE_SKILL_DIR}` here is the folder of this
file, of `SKILL.md` and of `coordinate.md`.

Only the user's own open tickets of **this factory's Jira project**: one project at a time, never look at their other
ones. fx and an agent find and read the tickets themselves: never ask the user for a list. Nothing is written to Jira for
the plan, and no ticket starts before the user said yes to it.

| typed | do |
|---|---|
| a time (`3d`, `5d`, `1w`, `2w`: working days) | **A new schedule** |
| nothing | **Where it stands** |
| `done <KEYS>` | tickets finished elsewhere, or not wanted any more, only when the user says so: `python3 ${CLAUDE_SKILL_DIR}/fx schedule done <KEYS>` (a merged job is seen by itself), then **Working through it** when it was agreed |
| `stop` | `python3 ${CLAUDE_SKILL_DIR}/fx schedule stop`: no further ticket starts; what runs goes on |
| `next` | **In this session**, below |

## A new schedule

1. `python3 ${CLAUDE_SKILL_DIR}/fx schedule new <time> --language "<the language the user writes in>"`, with
   `--per-day <n>`, `--from <date>` or `--projects <A,B>` only when the user said so.
   `next: ask-project` (exit code 3) → ask which Jira project this factory works on, set `jira.projects` in
   `factory.json`, commit and push it, and run the command again.
   `next: none` → tell the user nothing open is assigned to them there, and stop.
2. `next: agent` → spawn the Agent tool with `subagent_type` `general-purpose`, `model` and `prompt` as fx gave them,
   `run_in_background: false`. It answers `failed` → show the reason and stop.
3. Run the `then` command. Exit code 6 → spawn it again once, with the same prompt and fx's `problems`, then run it
   again; a second time, stop and tell the user.
4. Show the user, in their language: a table of `days` (day, date, tickets with their summary, why); then, only when
   not empty, `ask` with each ticket's questions, `wait` and `later` with the reason, `late` (a due date at risk) and
   `notes`. Say how many tickets a day it counted on and from where (`per_day`, `per_day_from`; a guess is called a
   guess), and the path of `file`. Say it is saved (`saved`; it replaces the one before) and that `/auto-factory:schedule`
   is where to go on later. Then go on with **Working through it**, step 1.

Tickets change: for a new look, run it again. When the user wants it otherwise (another day, fewer a day), run it
again with the flag, or tell the agent what they said in one more line of its prompt.

## Where it stands

`python3 ${CLAUDE_SKILL_DIR}/fx schedule show`; show `days` as a table (day, date, ticket, state: `todo`, `working`, `review` is
a merge request waiting to be merged, `merged`, `done`, `closed`, `rejected`; `waits_for`), `finished` of `tickets`, and what
comes next. `next: ask-time` (exit code 3): nothing is saved yet; ask for a time and make one. Otherwise go on with
**Working through it**.

## Working through it

This session is now the coordinator: read `${CLAUDE_SKILL_DIR}/coordinate.md` in full and follow **In the coordinator**, with
the schedule deciding which ticket comes next (its steps 3 and 4 are the ones below).

1. `python3 ${CLAUDE_SKILL_DIR}/fx schedule work`. `next: ask`: the user has not said yes yet. Ask once, with AskUserQuestion:
   **start it** (Recommended: tickets `first` begin now, at most `side_by_side` at a time, each merge request is reviewed by
   itself, the next ticket starts when one is merged; the user answers questions and merges) / **change it first** /
   **only keep it**. On a yes: coordinate.md's step 1 (background sessions may write here), then the `then` command. That
   yes covers the tickets of this schedule and their reviews, also in a later session: do not ask for each. No to
   background sessions: **In this session**, below.
2. Do what `next` says, then run `fx schedule work` again until it says `wait`, `decide` or `finished`:
   - `follow-up`: for each of `merged`, its `command`, and **After a merge** in coordinate.md.
   - `open`: its `command`; one line to the user per ticket with its `attach` command. `not_opened` with a `why_not` that is
     not the limit: tell the user, and do not try the same one again and again.
   - `decide`: nothing can start by itself. Say for each of `needs_a_decision` what happened (its merge request was closed
     without a merge, or its ticket was rejected) and ask: again / drop it (`schedule done`). Tickets of `later` wait for
     these. Say it once also when `next` is something else.
   - `finished`: say so with a short list of what was merged, and offer a new schedule.
   - `wait`: run its `watch` in the background (`run_in_background: true`; one at a time) and end your turn. It ends by
     itself when a merge request is opened, merged or closed, or a session is gone, and costs nothing meanwhile. When it
     ends, or a session's message comes, deal with that first and then start again at step 2.

   `stopped` (whatever `next` says): that ticket's session is gone and its job is not finished. Run its `command` once, which
   goes on with the job; the same ticket a second time: tell the user instead.
3. **Each of `not_merged_yet`**, by its `review`:
   - `open-first`: the user opens the merge request themselves; give them the link.
   - `needed`: nobody reviewed the commit that is on it now. Open the review without asking (coordinate.md, **A merge
     request**), unless you already did for this commit.
   - `running`: nothing.
   - `done`: with nothing left to fix, the user has the link and merges it; findings they chose to fix are with the ticket's
     session. Remind them once when a merge is all that holds up the next ticket, not every time.
4. **A later session.** `/auto-factory:schedule` in a new conversation picks it all up. `python3 ${CLAUDE_SKILL_DIR}/fx session
   list`: tell each `open` session whose `coordinator` is another name, with SendMessage, that this one is the coordinator
   now and to send again what still waits for an answer.

A ticket the user names that is not in the schedule: open it the same way (coordinate.md, step 3); it takes a place too.

## In this session

Without background sessions, bit by bit and by hand. Read `${CLAUDE_SKILL_DIR}/SKILL.md` in full first.

**`schedule next`** runs the next tickets; typing it is the user's yes. `python3 ${CLAUDE_SKILL_DIR}/fx schedule next`:
- `next: run`: do as if the user had typed `command` (`/auto-factory:code` with the tickets of `run`, at most 3), with everything that
  asks (branches, ZAP) and the 3 jobs a session may drive; past that, **A new session**.
- `next: waiting`: nothing can start. Say for each of `waiting` what it needs: merge its pull request (`review`), go on with its job
  (`working`: `/auto-factory:code resume <KEY>`), decide (`closed`, `rejected`), or the tickets it waits for.
- `next: finished`: all done; offer a new schedule.

When such a job is handed off, end its report with one line: `/auto-factory:code schedule next` goes on.
