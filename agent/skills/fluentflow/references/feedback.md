## Feedback and a user's own writing preferences

Work in the user's current agent (Codex, Claude Code or another host); no
Claude installation or model call is needed just to read or save preferences.
Do not monitor all their notes in the background. Look at the feedback and
edits they brought into this conversation, and at the studied records
FluentFlow kept when they clicked 学完了; fetch a relevant note or a kept
version only when it helps understand that change.

0. **Record what they say about a note when they say it.** Every error or
   omission they point out while reading or studying a note is recorded at
   once with `record_note_feedback` (`kind=one_off`, their words, the note
   text and `task_id`), and "this note is fine" as `kind=fine`; do not wait
   until it becomes a rule. When they say they finished studying a note, call
   `mark_studied` (with `verdict` only if they said good, wrong or missing).
   When the user explicitly skips a failed task, call `dismiss_problem(task_id)` to remove it from open problems without deleting files or retrying. Use `dismissed=false` to undo.
   - **Go through studied records.** Before working on how notes are written,
     and when they mark a note studied, read `list_note_feedback` for
     `kind=studied` records with `reviewed=false`. Read the changes (all of
     them in `changes_file`) and judge each yourself: a corrected fact or
     name, a thought or question of their own, or a problem with how notes
     are written (a point left out, wrong emphasis, structure). Record each
     corrected fact as `one_off` and each writing problem as `pattern` (with
     `criterion`), both with that record's `study_id`; when none is a writing
     problem, record one `kind=fine` with its `study_id`, so it reads as
     reviewed. A verdict of wrong or missing with no changes means the
     problem was not written down: ask them once what it was.
   - When the same kind of writing problem has been recorded twice, show
     them both passages and propose the rule (steps 3 to 6). Once is not
     enough.
1. **Fix the note they pointed at first**, when they asked for a correction.
   Find it with `list_tasks` (the title shown in their screenshot), read with
   `get_task_package`, and save the corrected whole note with `save_agent_note`
   and its `base_version`. Use the note's kept versions or modification record
   when comparing what was generated and what the user edited.
2. **Separate a one-off correction from a lasting preference.** A corrected
   name or number is a fact about this recording; a thought or question the
   user added is their content. Neither is a writing preference by itself.
   Repeated changes can suggest one, but do not prove it. If the user gives a
   note they like, ask which aspects they want to keep rather than copying
   every incidental feature of it.
3. **Confirm the effect and scope in plain language.** For example, "Should
   future follow-along notes use paragraphs, keeping tables for comparisons?"
   Show the proposed rule and the edit or feedback it comes from. Wait for
   agreement before changing future notes. An explicit instruction such as
   "from now on, always do this" already counts; do not ask again. Read the
   latest rules with `get_note_skill`; avoid duplicates and mention conflicts.
   A recurring problem means the current rule did not work: inspect that rule
   and its earlier feedback instead of adding another copy.
4. **Verify in proportion to the change.** For wording, numbering or formatting,
   rewrite only a short affected excerpt once and check it against the request
   and source. For content selection, compression or structure, compare on
   representative excerpts from two or three relevant recordings and check
   for lost facts and conflicts with existing preferences. Rerun only earlier
   feedback cases the change could affect. Do not require three independent
   rewrites or a full recording for every small change. The current agent can
   do a small check itself; say what was checked and what remains unverified.
   If a check fails, revise before saving. Never invent verification or silently
   switch to a key billed per call. A model-output test follows the project's
   test-copy and cost rules; an actual requested note revision uses its normal
   versioned save.
5. **Save the confirmed preference, with a way back.** Record its source with
   `record_note_feedback` (`kind=pattern`, the user's words in `problem`, a
   concrete `criterion`, and a relevant excerpt; `task_id` when applicable).
   Merge it into the right place in the user's full skill, keeping unrelated
   rules. Call `apply_note_rule` with the feedback ids, the actual number of
   successful sample checks in `rounds`, a short account in `evidence`, and
   the `base_version` returned by `get_note_skill`. A version conflict requires
   reading again and merging; do not omit the version to bypass it. Existing
   notes are not rewritten just because their future writing rules changed.
6. Tell the user what changed, its scope, and that the old writing rules remain
   available in Settings → Write notes → Restore changes. The current writing
   rules and the historical changes and their sources are visible there.
