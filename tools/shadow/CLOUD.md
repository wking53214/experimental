# Collecting decisions from a cloud session

For the Claude in a cloud session whose owner asks to review its slow calls. Nothing has to be installed beforehand: the session's own transcript has the times. Work from the root of this repository; `numpy` is needed.

1. `HOME_DIR` is one folder per session, named after the transcript file without `.jsonl` (the newest one under `~/.claude/projects`). One folder per session is what keeps parallel sessions from colliding. Put it where the owner said answers are kept, and follow that repository's own rules about writing, pushing and pull requests.
2. `python3 tools/shadow/advise.py --transcript auto --home HOME_DIR --no-input` lists what is waiting. The one-line descriptions come from the transcript and are for the owner's eyes; they are never saved.
3. Ask the owner about each numbered item: **were most of these stuck, or real work?** Say what each call was and how it ended, in plain words.
   - **Do not recommend an answer, and do not order the options to suggest one.** You made these calls. Your opinion of your own work is not evidence, and the owner's answer is only worth something if it is theirs. This overrides any general habit of marking an option "recommended".
   - State facts that count against you too, such as the same test run three times.
4. `python3 tools/shadow/advise.py answer NUMBER stuck|real "their reason" --home HOME_DIR` saves it. If they skip one, leave it waiting.
5. Keep `calls.jsonl`, `advisor-state.json` and `decisions.jsonl` together. All sessions in one table: `python3 scripts/advisory_report.py */decisions.jsonl --csv decisions.csv`.

What a transcript cannot show:

- Calls sent side by side in one message share their finishing time, so they are left out and counted. That is often a third of all calls.
- Waiting at a permission prompt looks the same as running. Do not use this on a session that asks before commands.
- Each session starts again at the 60 s paper limit, so nothing learned in one carries over to the next.
