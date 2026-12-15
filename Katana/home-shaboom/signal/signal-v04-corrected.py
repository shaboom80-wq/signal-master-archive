from pathlib import Path
import re

def find_notes(directory):
    """
    Discover .txt/.md files via rglob() in the given directory.
    Log and skip anything else.
    """
    notes = []
    for path in Path(directory).rglob('*'):
        if path.is_file() and path.suffix.lower() in ['.txt', '.md']:
            if path.resolve() != Path('report.txt').resolve():  # Exclude the generated report's exact path
                notes.append(path)
        elif path.is_file():
            print(f"Skipping file: {path} (Unsupported extension)")
    return notes

def read_note(file_path):
    """
    Read a note with UTF-8 encoding.
    Catch and log UnicodeDecodeError, return None on failure.
    """
    try:
        with open(file_path, 'r', encoding='utf-8') as file:
            content = file.read()
        return content
    except UnicodeDecodeError as e:
        print(f"Failed to decode {file_path}: {e}")
        return None

def analyze_note(content):
    """
    Extract stats from the note content: word count, line count, and a title guess.
    """
    if content is None:
        return None

    line_count = len(content.splitlines())
    word_count = len(re.findall(r'\w+', content))
    title_guess = re.search(r'^# (.+)$', content, re.MULTILINE)
    title_guess = title_guess.group(1) if title_guess else "No Title"

    return {
        'line_count': line_count,
        'word_count': word_count,
        'title_guess': title_guess
    }

def build_report(notes, root_directory):
    """
    Tie the above together and write results to report.txt.
    """
    report_content = f"Report for notes in directory: {root_directory}\n\n"
    report_content += f"Total files: {len(notes)}\n\n"
    
    if notes:
        report_content += "Details of each file:\n"
        for note in notes:
            content = read_note(note)
            analysis = analyze_note(content)
            if analysis:
                report_content += f"File: {note.name}\n"
                report_content += f"  - Lines: {analysis['line_count']}\n"
                report_content += f"  - Words: {analysis['word_count']}\n"
                report_content += f"  - Title Guess: {analysis['title_guess']}\n"
            else:
                report_content += f"File: {note.name} (Failed to analyze)\n"
    else:
        report_content += "No files found in the directory.\n"

    with open('report.txt', 'w', encoding='utf-8') as report_file:
        report_file.write(report_content)

# Main execution
if __name__ == "__main__":
    directory = input("Enter the directory path: ")
    notes = find_notes(directory)
    build_report(notes, directory)
