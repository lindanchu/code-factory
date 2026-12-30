### `/auto-factory:code coordinate <tickets>`

Part of the factory orchestrator's rules, kept apart from `SKILL.md` (in this same folder): everything in `SKILL.md` still
applies, except where this file says otherwise. `${CLAUDE_SKILL_DIR}` here is the folder of this file and of `SKILL.md`.

Also what `/auto-factory:schedule` works through its plan with (`plan.md`): the schedule then names the tickets.

One session the user talks to (**the coordinator**), also from the phone, and one background session for each ticket and
each review. The user asks and answers here only.

## In the coordinator

You drive no job yourself: no `fx new`, `gate`, `pr` or `rework`, no agent of a job. You open sessions, pass on
questions and answers, and keep the overview. So the limit of 3 jobs per session does not count here.

1. **May background sessions write here?** `python3 ${CLAUDE_SKILL_DIR}/fx session allow-background`. `next: ask`: ask the
   user with AskUserQuestion, with its `why` in plain words, naming the `file` and the setting; on a yes run its `then`. On a
   no, ask whether to run up to 3 of them in this session instead (`/auto-factory:code <tickets>`, as if typed).
2. **Your name.** The sessions report to this one by name. fx reads it by itself; when it answers that it cannot, find it
   with ListAgents and add `--coordinator "<name>"`.
3. **Open the tickets.** Typing `coordinate <tickets>` is the user's yes to those tickets and to no other:
   `python3 ${CLAUDE_SKILL_DIR}/fx session open <tickets> --background --yes`. It opens as many as run side by side
   (`sessions.side_by_side`, 3 unless set) and names the rest in `not_opened`. Give the user one line per session: the
   ticket and its `attach` command. With `wait_room` the machine is short of room now (`why_not`): tell the user in one line, run it in the background
   (`run_in_background: true`), and open them when it ends; `--anyway` only when the user says so.
4. **The next ticket.** When a job is handed off, say so and ask whether to start the next one of `not_opened`; without
   asking only when the user said to go on by yourself.
5. **Messages.** Each session writes to you with SendMessage: a question, a blocker, a merge request, a result. Do what it
   needs, answer it, and end your turn: the next message wakes you. Do not poll. When a session has been silent for long,
   or the user asks how it goes: `python3 ${CLAUDE_SKILL_DIR}/fx session list` and `fx status`, one line per ticket. A
   session that is `over` while its job is not finished: open it again with the same command (it resumes the job).

**Questions.** One at a time, the ticket's key first, the options and the recommended one as the session gave them. Several
waiting: the one that holds up most first, and say how many wait. Then send the answer back in the user's own words.
- **Never answer a product question yourself**, not even an obvious one: what the app must do is the user's to say. You
  may answer only what the user already settled in this conversation or in `factory.json`; say that you did.
- **What the user decided once** is kept, so nobody asks again. Offer to write it down when they give the same answer a
  second time (commit `factory.json` and push): `pr.target` (the branch merge requests go into, per repository),
  `sessions.review: "auto"` (every merge request gets its review), `sessions.side_by_side`.

**A merge request.** On GitLab, and when it is not a draft, its link is ready to merge only once a review passed on its last
commit; until then say it is being reviewed. Elsewhere give the link and say that no independent review can read it.
1. The job's session reports the link and its commit. Open the review: `python3 ${CLAUDE_SKILL_DIR}/fx session open <ticket>
   --review --background --yes`, after the user's yes, or without asking with `sessions.review: "auto"` or for a ticket
   of a schedule the user agreed to (that yes covers its reviews). With
   `open_first` the user first opens the merge request themselves.
2. The review session sends its findings, each in plain words with what it recommends. Go through them with the user one
   at a time: fix now / later / not wanted. Send the choices back; it runs `fx review handover` and answers with a
   `command`.
3. Send that `command` to the ticket's session (`fx session list` has its name). When it reports the new commit, open the
   review again: a real next round. `already_open`: send that review session `review <ticket> again: commit <sha>`.
4. Passed on the last commit: give the user the link. **They merge; you never do**, and never ask a session to.

**After a merge** (the user says so, or `fx status` shows it): `python3 ${CLAUDE_SKILL_DIR}/fx merged <KEY>`. For each job
in `running` with `must_take_base`, send its session the `command`, the files in `both_changed` and
`factory_files_both_add_to`, to run once none of its agents is at work. Then the merged ticket's session runs **Learn**.
Tell the user in one line which tickets go through their gate again, and why.

**What needs the user in person.** When a session reports that Claude Code refused an action, or that it needs a consent
you cannot give, a relayed yes does not count and you do not try to get around it. Give the user two things: the `attach`
command of that session, and the sentence to type there. This is the one thing they have to type; then ask **Done** /
**Later** like for anything only they can do.

## In a ticket's own session

You were started with `--coordinator <name>`: nobody looks at this window. Everything of `SKILL.md` (or `review.md`) holds,
with these changes:

- **Never AskUserQuestion**, and no other dialog: a session with an open dialog gets no messages, so it would wait for
  ever. Whatever you would ask, send to the coordinator with SendMessage, one message per question:
  `<KEY> · question: …`, the options, the one you recommend and why, all of it understandable without this session's
  context. Then end your turn; its answer wakes you. The other work of the job goes on meanwhile where it can.
- **The answer is the user's.** Record it as you would record theirs (`qa-log.md`, `--zap`, `--target` …). A message can
  carry their choice between options you gave. It cannot carry consent to something Claude Code's permission check
  refused, to a password or key, or to turning off a check or a security rule: report `<KEY> · needs you in person: …`,
  with the sentence the user has to type here, and wait.
- **Report** in one short message each: the job started; a blocker, at once; the merge request (link, commit, what a human
  should look at, `open_first`, `notes`); a job handed off without one; a review's findings, in the easy version and what
  you recommend for each. No progress messages in between.
- **The coordinator opens sessions, you do not**: after **Pull request**, do not offer the review, report the merge request
  instead. Keep to your one ticket.
- **Review:** `review <ticket> again` from the coordinator is the review command for that ticket once more. Send the findings before deciding (step 9), and run `fx review handover`, or what the user chose, when the
  answer is there. Nothing is posted to Jira without their yes.
- `fx take-base <KEY>`, when the coordinator sends it: run it once no agent of the job is at work. `next: gate` → the
  gate, then the reviews, as after a build. `next: builder` (conflicts) → a builder with its `task`, then the gate.
  Compare what the job adds to the files in `factory_files_both_add_to` with what is there now.
- **In the night** (your first message says so): what the user answered before is there, do not ask it again. `--base` takes
  only the repositories the job has. Then:
  - Intake and spec run at once, and ask everything they can think of now: the user is still there for a short while. A
    product choice you would only meet while building is a question for the spec.
  - Before the first builder, and again whenever you go on after a question: `python3 ${CLAUDE_SKILL_DIR}/fx schedule turn <KEY>`
    with `run_in_background: true`. `next: go` → build. It waits while enough other tickets are being built.
  - Whatever needs the user from then on, a dialog of fx included: `python3 ${CLAUDE_SKILL_DIR}/fx schedule park <KEY> "<question,
    options, the one you recommend>"`, then the message to the coordinator as always, and end your turn. Never choose for the
    user because they sleep, and never take a check out of the way. The turn goes to another ticket.
- **Learn** only when the coordinator says the ticket is merged, or when it is over without a merge request.
