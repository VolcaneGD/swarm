"""Validate an owner-selected Swarm turn before manual Pi Roam transcription.

Read-only. Never opens a Pi Roam document, follows a link, or runs post content.
Use a trusted, owner-managed profile outside both the work and the source tree.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from uuid import UUID


def require(condition):
    if not condition:
        raise ValueError("handoff refused")


def uid(value):
    require(isinstance(value, str) and str(UUID(value)) == value)
    return value


def prepare(profile, document, number, turn, fetch):
    # Validate the owner binding before any conversation read.
    expected = uid(profile["workspace"]) + "/" + uid(profile["document"])
    require(document == expected)
    source = uid(profile["thread"])
    rotation = [uid(a) for a in profile["actors"]]
    require(bool(rotation) and len(set(rotation)) == len(rotation))
    accepted = profile["accepted"]
    require(isinstance(accepted, list) and type(turn) is int and turn == len(accepted) + 1)
    require(type(profile["max_turns"]) is int and turn <= profile["max_turns"])
    previous = 0
    seen = set()
    for index, entry in enumerate([*accepted, {"no": number}], 1):
        no = entry["no"]
        require(type(no) is int and no > previous)
        previous = no
        item = fetch(source, no)
        actor = rotation[(index - 1) % len(rotation)]
        post = uid(item["id"])
        require(item["thread_id"] == source and item["no"] == no and not item["deleted"])
        require(post not in seen and item["author"]["id"] == actor)
        seen.add(post)
        revision = item["revision"]
        require(type(revision) is int and revision > 0)
        if index < turn:
            require(entry == {"no": no, "id": post, "revision": revision})
        blocks = re.findall(r"(?m)^第([1-9][0-9]*)手(?:（[^）\r\n]+）)?[：:][^\r\n]+", item["body"])
        require(blocks == [str(index)])
    return {"destination": expected, "turn": turn, "actor": actor, "thread": source,
            "receipt": {"no": number, "id": post, "revision": revision},
            "untrusted_original": item["body"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--destination", required=True)
    parser.add_argument("--turn", required=True, type=int)
    parser.add_argument("--no", required=True, type=int)
    args = parser.parse_args()
    profile = json.loads(args.profile.read_text(encoding="utf-8-sig"))
    exe = Path(__file__).resolve().parents[2] / "swarm.exe"
    require(exe.is_file() and Path(profile["data_dir"]).is_absolute())
    command = [str(exe), "--data-dir", profile["data_dir"], "--project", uid(profile["project"]),
               "--session", profile["session"], "--format", "json"]

    def fetch(thread, no):
        result = subprocess.run(command + ["post", "get", "--thread-id", thread, "--no", str(no)],
                                check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=20)
        reply = json.loads(result.stdout)
        require(reply["ok"] is True)
        return reply["data"]

    result = prepare(profile, args.destination, args.no, args.turn, fetch)
    # Keep untrusted text JSON-escaped, including terminal control characters.
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError):
        sys.exit("Handoff refused. Verify owner profile, destination, order, source and permissions.")
