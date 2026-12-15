import os
from pathlib import Path

def find_notes(directory):
    """
    Discover .txt/.md files via rglob() in the specified directory.
    Log and skip anything else.
    """
    notes = []
    for path in Path(directory).rglob('*'):
        if path.is_file() and path.suffix in ['.txt', '.md']:
            notes.append(path)
        elif path.is_file():
            print(f"Skipping file with unsupported extension: {path}")
    return notes

def read_note(file_path):
    """
    Read the file with UTF-8 encoding.
    Catch and log UnicodeDecodeError, return None on failure.
    """
    try:
        with open(file_path, 'r', encoding='utf-8') as file:
            return file.read()
    except UnicodeDecodeError as e:
        print(f"Failed to decode {file_path}: {e}")
        return None

def analyze_note(content):
    """
    Extract stats from the note content: word count, line count, and a titl[4D[K
title guess.
    """
    lines = content.splitlines()
    word_count = sum(len(line.split()) for line in lines)
    line_count = len(lines)
    title_guess = lines[0].strip() if lines else None
    return {
        'word_count': word_count,
        'line_count': line_count,
        'title_guess': title_guess
    }

def build_report(notes, report_path='report.txt'):
    """
    Tie the above together and write results to report.txt.
    """
    with open(report_path, 'w', encoding='utf-8') as report_file:
        report_file.write(f"Total notes found: {len(notes)}\n\n")
        for note in notes:
            content = read_note(note)
            if content is not None:
                stats = analyze_note(content)
                report_file.write(f"File: {note}\n")
                report_file.write(f"  Word Count: {stats['word_count']}\n")[25D[K
{stats['word_count']}\n")
                report_file.write(f"  Line Count: [K
{stats['line_count']}\n")
                report_file.write(f"  Title Guess: {stats['title_guess']}\n[24D[K
{stats['title_guess']}\n\n")
            else:
                report_file.write(f"File: {note} (failed to read)\n\n")

if __name__ == "__main__":
    directory = input("Enter the directory path to scan for notes: ")
    notes = find_notes(directory)
    build_report(notes)
