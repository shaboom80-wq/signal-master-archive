#!/usr/bin/env python3
"""Small, dependency-free Ollama client for prompt files and clean saved output."""
import argparse
import json
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description="Run an Ollama prompt and save raw response text.")
    parser.add_argument("prompt", type=Path, help="UTF-8 text file containing the prompt")
    parser.add_argument("--attach", type=Path, help="Python file to append as a fenced code block")
    parser.add_argument("--out", type=Path, default=Path("ollama-response.txt"))
    parser.add_argument("--model", default="qwen2.5-coder:14b")
    parser.add_argument("--url", default="http://127.0.0.1:11435")
    args = parser.parse_args()

    try:
        prompt = args.prompt.read_text(encoding="utf-8")
        if args.attach:
            source = args.attach.read_text(encoding="utf-8")
            prompt += f"\n\nOriginal script:\n```python\n{source.rstrip()}\n```\n"

        body = json.dumps({
            "model": args.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": True,
            "options": {"num_ctx": 4096},
        }).encode("utf-8")
        req = Request(
            args.url.rstrip("/") + "/api/chat", data=body,
            headers={"Content-Type": "application/json"},
        )
        print(f"Model: {args.model} | Saving: {args.out}", file=sys.stderr)
        with urlopen(req, timeout=1200) as response, args.out.open("w", encoding="utf-8") as saved:
            for line in response:
                event = json.loads(line)
                if "error" in event:
                    raise RuntimeError(event["error"])
                chunk = event.get("message", {}).get("content", "")
                if chunk:
                    print(chunk, end="", flush=True)
                    saved.write(chunk)
                if event.get("done"):
                    tokens = event.get("eval_count", 0)
                    seconds = event.get("eval_duration", 0) / 1e9
                    if seconds:
                        print(f"\n\n{tokens / seconds:.2f} tokens/s; {tokens} tokens", file=sys.stderr)
                    break
        print(f"\nSaved clean response to {args.out}", file=sys.stderr)
    except (OSError, UnicodeError, ValueError, HTTPError, URLError, RuntimeError) as exc:
        parser.exit(1, f"Error: {exc}\n")


if __name__ == "__main__":
    main()
