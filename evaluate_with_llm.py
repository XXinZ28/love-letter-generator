"""Prepare anonymous letters for an LLM evaluator and import its JSON response."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from run_experiment import CRITERIA, RATER_FIELDS, read_rows, write_rows


ITEM_FIELDS = ("context", "tone", "memory", "letter")


def build_request(packet_dir):
    rows = read_rows(packet_dir / "blind_letters.csv")
    if not rows or any(not row.get(field) for row in rows for field in RATER_FIELDS):
        raise ValueError("Provide a complete blinded packet.")
    if len({row["packet_id"] for row in rows}) != 1:
        raise ValueError("Use a single blinded packet.")
    if len({row["letter_id"] for row in rows}) != len(rows):
        raise ValueError("The blinded packet contains duplicate letter IDs.")

    items = {}
    for row in rows:
        signature = tuple(row[field] for field in ITEM_FIELDS)
        if signature not in items:
            items[signature] = f"J{len(items) + 1:03}"

    payload = {
        "source_examples": (packet_dir / "inspiring_letters.txt").read_text(
            encoding="utf-8-sig"
        ),
        "items": [
            {"item_id": item_id, **dict(zip(ITEM_FIELDS, signature))}
            for signature, item_id in items.items()
        ],
    }
    digest = sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()
    request = {"request_id": digest, **payload}
    item_by_letter = {
        row["letter_id"]: items[tuple(row[field] for field in ITEM_FIELDS)]
        for row in rows
    }
    return request, rows, item_by_letter


def validate_response(request, response):
    if not isinstance(response, dict) or set(response) != {"request_id", "ratings"}:
        raise ValueError("Expected a JSON object with request_id and ratings.")
    if response["request_id"] != request["request_id"]:
        raise ValueError("The evaluation response is for a different request.")
    if not isinstance(response["ratings"], list):
        raise ValueError("Expected ratings to be a JSON array.")

    expected = {item["item_id"] for item in request["items"]}
    required = {"item_id", *CRITERIA, "notes"}
    by_id = {}
    for rating in response["ratings"]:
        if not isinstance(rating, dict) or set(rating) != required:
            raise ValueError("Each rating must have an item ID, three scores, and notes.")
        item_id = rating["item_id"]
        if not isinstance(item_id, str) or item_id not in expected or item_id in by_id:
            raise ValueError(f"Unexpected or repeated item ID: {item_id!r}.")
        for criterion in CRITERIA:
            score = rating[criterion]
            if type(score) is not int or not 1 <= score <= 5:
                raise ValueError(f"{item_id}: {criterion} must be an integer from 1 to 5.")
        if not isinstance(rating["notes"], str) or not rating["notes"].strip():
            raise ValueError(f"{item_id}: supply a brief note about the letter.")
        by_id[item_id] = {field: rating[field] for field in (*CRITERIA, "notes")}

    if by_id.keys() != expected:
        raise ValueError(f"Missing rating IDs: {', '.join(sorted(expected - by_id.keys()))}.")
    return by_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("prepare", "collect"):
        subparser = commands.add_parser(command)
        subparser.add_argument("--packet", type=Path, required=True)
        subparser.add_argument("--output", type=Path, required=True)
        if command == "collect":
            subparser.add_argument("--response", type=Path, required=True)
    args = parser.parse_args()

    try:
        if args.output.exists():
            raise ValueError(f"Choose a new output file: {args.output}.")
        request, rows, item_by_letter = build_request(args.packet)
        if args.command == "prepare":
            with args.output.open("x", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps(request, ensure_ascii=False, indent=2) + "\n")
        else:
            response = json.loads(args.response.read_text(encoding="utf-8-sig"))
            ratings = validate_response(request, response)
            fields = (*RATER_FIELDS, *CRITERIA, "notes")
            rated_rows = [
                {field: row[field] for field in RATER_FIELDS}
                | ratings[item_by_letter[row["letter_id"]]]
                for row in rows
            ]
            write_rows(args.output, fields, rated_rows, mode="x")
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
