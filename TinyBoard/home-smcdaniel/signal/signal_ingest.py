import re
from pathlib import Path
from datetime import datetime

def find_notes(directory):
    valid_notes = []
    skipped_notes = []  

    for path in Path(directory).rglob("*"):
        if path.is_file():
            if path.suffix.lower() in (".txt", ".md"):
                valid_notes.append(path)
            else:
                print(f"SKIPPED (not .txt/.md): {path.name}")
                skipped_notes.append(path)
    return valid_notes, skipped_notes
    
def read_note(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except UnicodeDecodeError as e:
        print(f"SKIPPED (decode error): {path.name} — {e}")
        return None

def analyze_note(path, content):
    lines = content.splitlines()
    words = content.split()

    mojibake_markers = ["â€™", "â€œ", "â€", "Ã©", "Ã¨", "â€\""]
    control_chars = [c for c in content if ord(c) < 32 and c not in ("\n", "\r", "\t")]
    longest_line = max((len(l) for l in lines), default=0)

    topic = "(empty file)"
    for line in lines:
        if line.strip():
           topic = line.strip()
           break
    return {
        "word_count": len(words),
        "line_count": len(lines),
        "last_modified": datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d"),
        "topic_guess": topic,
        "is_short": len(words) < 5,
        "has_bullets": any(line.strip().startswith(("-", "*", "•")) for line in lines),
        "has_smashed_words": any(len(w) > 40 for w in words),
        "has_control_chars": len(control_chars) > 0,
        "has_mojibake": any(m in content for m in mojibake_markers),
        "has_wall_of_text": longest_line > 1000,
        "token_estimate": len(content) // 4,
        "date_in_filename": bool(re.search(r"\d{1,2}[_\-]\d{1,2}[_\-]\d{2,4}", path.stem)),
        "risky_filename_chars": bool(re.search(r"[ ()\[\]&$!]", path.name)),
        "possible_duplicate_name": bool(re.search(r"\.text\.txt$|copy|\(\d\)", path.name, re.IGNORECASE)),
        "has_links": bool(re.search(r"https?://|www\.", content)),
        "has_markdown_syntax": bool(re.search(r"^#{1,6}\s|\[ \]|\[x\]", content, re.MULTILINE)),
    }

def build_report(results, skipped_notes, output_path):
    lines = []
    lines.append("SIGNAL — PHASE 1 NOTE INGESTION REPORT")
    lines.append(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append(f"Total notes analyzed: {len(results)}")
    lines.append("=" * 60)
    lines.append("")

    for path, info in results:
        flags = []
        if info["is_short"]:
            flags.append("SHORT")
        if info["has_bullets"]:
            flags.append("bullets")
        if info["has_smashed_words"]:
            flags.append("smashed-words")
        if info["has_control_chars"]:
            flags.append("CONTROL-CHARS")
        if info["has_mojibake"]:
            flags.append("MOJIBAKE")
        if info["has_wall_of_text"]:
            flags.append("wall-of-text")
        if info["date_in_filename"]:
            flags.append("date-in-name")
        if info["risky_filename_chars"]:
            flags.append("risky-filename")
        if info["possible_duplicate_name"]:
            flags.append("POSSIBLE-DUPLICATE")
        if info["has_links"]:
            flags.append("has-links")
        if info["has_markdown_syntax"]:
            flags.append("md-syntax")

        lines.append(f"- {path.name}")
        lines.append(f"    {info['word_count']} words, {info['line_count']} lines, ~{info['token_estimate']} tokens, modified {info['last_modified']}")
        lines.append(f"    topic guess: {info['topic_guess'][:60]}")
        if flags:
            lines.append(f"    flags: {', '.join(flags)}")
        lines.append("")
    lines.append("SKIPPED_FILES (not .txt/.md)")
    lines.append("_" * 60)
    for path in skipped_notes:
        lines.append(f"_ {path.name}")
    lines.append("")
    report_text = "\n".join(lines)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(report_text)

    return report_text

if __name__ == "__main__":
    notes_dir = "/var/home/smcdaniel/Downloads/notes_phase1"
    report_path = "/var/home/smcdaniel/signal/phase1_report.txt"

    notes, skipped_notes = find_notes(notes_dir)
    print(f"\nFound {len(notes)} valid notes.")

    results = []
    read_ok = 0
    read_failed = 0
    for path in notes:
        content = read_note(path)
        if content is None:
            read_failed += 1
            continue
        read_ok += 1
        info = analyze_note(path, content)
        results.append((path, info))

    print(f"Read successfully: {read_ok}")
    print(f"Failed to read: {read_failed}")

    build_report(results, skipped_notes, report_path)
    print(f"\nReport written to: {report_path}")
