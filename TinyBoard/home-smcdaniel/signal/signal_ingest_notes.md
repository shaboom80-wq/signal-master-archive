# Signal — Phase 1 Ingestion Script Notes

File: signal_ingest.py
Purpose: scan notes_phase1, read them, analyze them, write a report.
Report output: phase1_report.txt

---

## find_notes(directory)
Walks the given folder (and subfolders) looking for files.
- Keeps only .txt and .md files
- Prints "SKIPPED (not .txt/.md): filename" for anything else
- Returns a list of file paths (not their contents yet)

## read_note(path)
Opens one file and reads its text.
- Returns the text content if it reads clean
- If the file has a bad/broken encoding (UnicodeDecodeError), it prints
  "SKIPPED (decode error): filename — reason" and returns None instead
  of crashing or guessing at the broken text

## analyze_note(path, content)
Takes one file's text and checks it 16 different ways, returning a
dictionary of results:

1. word_count — how many words
2. line_count — how many lines
3. last_modified — date the file was last changed
4. topic_guess — first line of the file (rough guess at what it's about)
5. is_short — flags "SHORT" if fewer than 5 words
6. has_bullets — flags "bullets" if any line starts with -, *, or •
7. has_smashed_words — flags "smashed-words" if any single word is 
   longer than 40 characters (likely missing spaces)
8. has_control_chars — flags "CONTROL-CHARS" if invisible/junk 
   characters are found (could break downstream tools)
9. has_mojibake — flags "MOJIBAKE" if garbled encoding artifacts are
   found (like â€™ instead of an apostrophe)
10. has_wall_of_text — flags "wall-of-text" if one single line is 
    longer than 1000 characters (no line breaks at all)
11. token_estimate — rough guess at LLM token count (characters ÷ 4)
12. date_in_filename — flags "date-in-name" if the filename has 
    something that looks like a date (e.g. 8_8_26)
13. risky_filename_chars — flags "risky-filename" if the filename has 
    spaces, parentheses, brackets, or other characters that can break 
    terminal commands unless quoted
14. possible_duplicate_name — flags "POSSIBLE-DUPLICATE" if the 
    filename looks like a copy (e.g. ends in .text.txt, has "copy", 
    or has a (1) in it)
15. has_links — flags "has-links" if a URL (http/https/www) is found
16. has_markdown_syntax — flags "md-syntax" if markdown headers (#) 
    or checkboxes ([ ] / [x]) are found

## build_report(results, output_path)
Takes the full list of (path, info) results from analyze_note() and:
- Formats them into a readable report (title, date generated, total
  count, then each note's stats and flags)
- Writes that report out to a real file (phase1_report.txt)
- Also returns the report text, in case it's needed elsewhere

## Main block (bottom of the script)
Ties everything together in order:
1. Runs find_notes() on notes_phase1
2. Loops through each found file, running read_note() then 
   analyze_note() on it
3. Tallies how many read successfully vs failed
4. Calls build_report() to write phase1_report.txt
5. Prints a confirmation message with the report's file path

---

## Known limitation (partly)
topic_guess now skips a blank and spaces-only lines at the top and uses the first
line with real text.the running log-problem still stands,because a logs first
 real line is still just a log entry

##             Status
v0.1 skeleton complete. All four functions implemented and tested 
against the real notes_phase1 folder (17 valid notes, 0 read 
failures). Per the blueprint: JSON output, Drive API auth, Obsidian 
writing, and any LLM involvement are all intentionally deferred to 
later phases.

   2026-09-28: topic_guess skips blank lines. Removed duplicate bug_log copy;
 notes folder now 16 valid notes.
   
   2026-09-28: Report now includes a skipped-files section.
 find_notes() returns (valid_notes, skipped_notes).
