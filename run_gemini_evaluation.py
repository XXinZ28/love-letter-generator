"""Prepare and run three blinded Gemini rating passes over the generated packet."""

import argparse
from contextlib import redirect_stdout
from datetime import datetime, timezone
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from random import Random
import re
from statistics import mean
from time import sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from evaluate_with_llm import build_request, validate_response
from run_experiment import CRITERIA, PROJECT, RATER_FIELDS, read_rows, summarize, write_rows


PACKET = PROJECT / "python_run_outputs"
PROMPT = PROJECT / "evaluator_prompt.md"
CRITERION_PROMPTS = PROJECT / "criterion_prompts"
DEFAULT_OUTPUT = PROJECT / "gemini_evaluation"
DEFAULT_KEY = PROJECT / ".gemini_api_key"
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/"
PASSES = 3
ATTEMPTS = 6


def write_json(path, value):
    with path.open("x", encoding="utf-8") as file:
        file.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def response_schema(criteria=CRITERIA):
    scores = {name: {"type": "integer"} for name in criteria}
    return {
        "type": "object", "required": ["request_id", "ratings"],
        "properties": {
            "request_id": {"type": "string"},
            "ratings": {"type": "array", "items": {
                "type": "object", "required": ["item_id", *criteria, "notes"],
                "properties": {"item_id": {"type": "string"}, **scores,
                               "notes": {"type": "string"}},
            }},
        },
    }


def prepare(output, model, temperature, per_criterion=False):
    if not re.fullmatch(r"gemini-[a-zA-Z0-9.-]+", model):
        raise ValueError("Use a Gemini model ID, without a URL or models/ prefix.")
    canonical, letters, _ = build_request(PACKET)
    count = len(canonical["items"])
    prompt = PROMPT.read_text()
    config = {"candidateCount": 1, "maxOutputTokens": 32768, "temperature": temperature,
              "responseMimeType": "application/json", "responseJsonSchema": response_schema()}
    # One request per criterion, so each score is given without seeing the other two.
    jobs = [(None, prompt, config)]
    if per_criterion:
        jobs = [(name, (CRITERION_PROMPTS / f"{name}.md").read_text(),
                 {**config, "responseJsonSchema": response_schema(("score",))}) for name in CRITERIA]
    protocol = {
        "status": "prepared_not_run", "prepared_at_utc": timestamp(),
        "provider": "Google Gemini API", "requested_model": model, "passes": PASSES,
        "canonical_request_id": canonical["request_id"],
        "rubric_sha256": {name or "all": sha256(text.encode()).hexdigest() for name, text, _ in jobs},
        "generation_config_without_seed": config,
        "per_criterion": per_criterion,
        "design": "Three fresh single-turn requests to one model. Only the item order and the "
                  "decoding seed change between passes. All three passes are kept.",
        "scenarios": len({row["memory"] for row in letters}),
        "letter_records_per_pass": len(letters), "unique_items_per_pass": count,
        "runs": [],
    }
    output.mkdir(parents=True, exist_ok=False)
    for index in range(PASSES):
        seed = 2026 + index
        payload = {key: value for key, value in canonical.items() if key != "request_id"}
        payload["items"] = list(payload["items"])
        Random(seed).shuffle(payload["items"])
        request = {"request_id": sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest(),
                   **payload}
        run = output / f"pass_{index + 1:02d}"
        run.mkdir()
        write_json(run / "blind_request.json", request)
        for name, text, job_config in jobs:
            folder = run / name if name else run
            folder.mkdir(exist_ok=True)
            api_request = {
                "systemInstruction": {"parts": [{"text": text}]},
                "contents": [{"role": "user", "parts": [{"text": json.dumps(request, ensure_ascii=False)}]}],
                "generationConfig": {**job_config, "seed": seed},
            }
            write_json(folder / "api_request.json", api_request)
            protocol["runs"].append({"directory": str(folder.relative_to(output)), "pass": run.name,
                                     "criterion": name, "order_seed": seed, "decoding_seed": seed,
                                     "request_id": request["request_id"],
                                     "api_request_sha256": sha256((folder / "api_request.json").read_bytes()).hexdigest()})
    write_json(output / "protocol.json", protocol)
    print(f"Prepared {PASSES} passes with {count} items in {output}. No model was contacted.")


def read_judgment(response):
    candidates = response.get("candidates", [])
    if len(candidates) != 1 or candidates[0].get("finishReason") != "STOP":
        raise ValueError("Expected one completed candidate with finishReason STOP; inspect api_response.json.")
    parts = candidates[0].get("content", {}).get("parts", [])
    return json.loads("".join(part.get("text", "") for part in parts if not part.get("thought")))


def collect_criterion(folder, request, response, criterion):
    """Validate a single-criterion response and return its scores and notes by item."""
    judged = read_judgment(response)
    if not isinstance(judged, dict) or judged.get("request_id") != request["request_id"]:
        raise ValueError(f"{folder}: the response is for a different request.")
    expected = {item["item_id"] for item in request["items"]}
    by_id = {}
    for rating in judged.get("ratings", []):
        item_id, score = rating.get("item_id"), rating.get("score")
        if item_id not in expected or item_id in by_id:
            raise ValueError(f"{folder}: unexpected or repeated item ID {item_id!r}.")
        if type(score) is not int or not 1 <= score <= 5:
            raise ValueError(f"{folder}: {item_id} needs an integer score from 1 to 5.")
        if not isinstance(rating.get("notes"), str) or not rating["notes"].strip():
            raise ValueError(f"{folder}: {item_id} needs a note.")
        by_id[item_id] = (score, rating["notes"].strip())
    if by_id.keys() != expected:
        raise ValueError(f"{folder}: missing item IDs {sorted(expected - by_id.keys())}.")
    write_json(folder / "model_response.json", judged)
    return by_id


def merge_criteria(run, request, scores):
    """Combine the three single-criterion responses of one pass into a full response."""
    merged = {"request_id": request["request_id"], "ratings": [
        {"item_id": item["item_id"], **{name: scores[name][item["item_id"]][0] for name in CRITERIA},
         "notes": " | ".join(f"{name}: {scores[name][item['item_id']][1]}" for name in CRITERIA)}
        for item in request["items"]]}
    return merged


def collect(run, response, judged=None):
    """Validate a saved provider response before creating ratings and a summary."""
    if judged is None:
        judged = read_judgment(response)
    request = json.loads((run / "blind_request.json").read_text())
    ratings = validate_response(request, judged)
    canonical, letters, item_by_letter = build_request(PACKET)
    if {item["item_id"]: item for item in request["items"]} != {
        item["item_id"]: item for item in canonical["items"]
    }:
        raise ValueError("Rated items differ from the generated packet.")
    write_json(run / "model_response.json", judged)
    rows = [{field: row[field] for field in RATER_FIELDS}
            | ratings[item_by_letter[row["letter_id"]]] for row in letters]
    write_rows(run / "ai_ratings.csv", (*RATER_FIELDS, *CRITERIA, "notes"), rows, mode="x")
    summary = StringIO()
    with redirect_stdout(summary):
        summarize(PACKET / "private_key.csv", [run / "ai_ratings.csv"], rater_kind="llm")
    (run / "paired_summary.md").write_text(summary.getvalue())
    return response.get("modelVersion") if response else None


def aggregate(output, protocol):
    """Average paired changes per criterion and memory theme, weighting scenarios equally."""
    pairs = {}
    for row in read_rows(PACKET / "private_key.csv"):
        pairs.setdefault(row["trial_id"], {})[row["algorithm"]] = row
    themes = sorted({pair["4"]["memory_theme"] for pair in pairs.values()})
    groups = {"all": themes, **{theme: [theme] for theme in themes}}
    passes = []
    for name in dict.fromkeys(entry.get("pass", entry["directory"]) for entry in protocol["runs"]):
        rows = {r["letter_id"]: r for r in read_rows(output / name / "ai_ratings.csv")}
        result = {}
        for group, members in groups.items():
            result[group] = {}
            for criterion in CRITERIA:
                by_scenario, changes = {}, []
                for pair in pairs.values():
                    if pair["4"]["memory_theme"] not in members:
                        continue
                    first, filtered = (int(rows[pair[a]["letter_id"]][criterion]) for a in ("4", "5"))
                    by_scenario.setdefault(pair["4"]["scenario_id"], []).append((first, filtered))
                    changes.append(filtered - first)
                result[group][criterion] = {
                    "first_draft": mean(mean(p[0] for p in ps) for ps in by_scenario.values()),
                    "filtered": mean(mean(p[1] for p in ps) for ps in by_scenario.values()),
                    "higher_tied_lower": [sum(c > 0 for c in changes), changes.count(0),
                                          sum(c < 0 for c in changes)],
                }
                result[group][criterion]["difference"] = (
                    result[group][criterion]["filtered"] - result[group][criterion]["first_draft"])
        passes.append({"pass": name, "groups": result})
    mean_across = {group: {criterion: {
        field: mean(p["groups"][group][criterion][field] for p in passes)
        for field in ("first_draft", "filtered", "difference")}
        for criterion in CRITERIA} for group in groups}
    (output / "aggregate_summary.json").write_text(json.dumps(
        {"status": "completed", "passes": passes, "mean_across_passes": mean_across},
        ensure_ascii=False, indent=2) + "\n")
    lines = ["# Mean ratings across the three passes", "",
             "| Theme | Criterion | First draft | Filtered | Mean paired change |",
             "|---|---|---:|---:|---:|"]
    for group in groups:
        for criterion in CRITERIA:
            m = mean_across[group][criterion]
            lines.append(f"| {group} | {criterion} | {m['first_draft']:.2f} | "
                         f"{m['filtered']:.2f} | {m['difference']:+.2f} |")
    lines += ["", "| Pass | Theme | Criterion | Change | Higher / tied / lower |", "|---|---|---|---:|---:|"]
    for p in passes:
        for group in groups:
            for criterion in CRITERIA:
                m = p["groups"][group][criterion]
                counts = " / ".join(map(str, m["higher_tied_lower"]))
                lines.append(f"| {p['pass']} | {group} | {criterion} | {m['difference']:+.2f} | {counts} |")
    (output / "aggregate_summary.md").write_text("\n".join(lines) + "\n")


def execute(output, key_file):
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key and key_file.is_file():
        api_key = key_file.read_text().strip()
    if not api_key:
        raise ValueError("No Gemini API key configured. Set GEMINI_API_KEY or use --key-file.")
    protocol = json.loads((output / "protocol.json").read_text())
    for entry in protocol["runs"]:
        run = output / entry["directory"]
        if (run / "execution.json").exists():
            raise ValueError("A request was already attempted. Prepare a new directory instead of retrying.")
        if sha256((run / "api_request.json").read_bytes()).hexdigest() != entry["api_request_sha256"]:
            raise ValueError("Prepared request changed. Prepare a new protocol before evaluating.")
    scores = {}
    for entry in protocol["runs"]:
        run = output / entry["directory"]
        execution = {"status": "started", "started_at_utc": timestamp(),
                     "requested_model": protocol["requested_model"], "attempts": []}
        write_json(run / "execution.json", execution)
        request = Request(ENDPOINT + protocol["requested_model"] + ":generateContent",
                          data=(run / "api_request.json").read_bytes(),
                          headers={"Content-Type": "application/json", "x-goog-api-key": api_key})
        try:
            for attempt in range(1, ATTEMPTS + 1):
                log = {"attempt": attempt, "started_at_utc": timestamp()}
                execution["attempts"].append(log)
                try:
                    with urlopen(request, timeout=300) as reply:
                        raw = reply.read()
                    log["http_status"] = 200
                    break
                except HTTPError as error:
                    (run / f"api_attempt_{attempt:02d}_error.json").write_bytes(error.read())
                    log["http_status"] = error.code
                    print(f"{entry['directory']} attempt {attempt}: HTTP {error.code}", flush=True)
                    if error.code not in {429, 500, 502, 503, 504} or attempt == ATTEMPTS:
                        raise ValueError(f"Gemini returned HTTP {error.code}; kept the error log and stopped.") from None
                    sleep(min(30 * 2 ** (attempt - 1), 300))
                finally:
                    log["finished_at_utc"] = timestamp()
            (run / "api_response.json").write_bytes(raw)
            response = json.loads(raw)
            if entry.get("criterion"):
                pass_dir = output / entry["pass"]
                request_json = json.loads((pass_dir / "blind_request.json").read_text())
                found = scores.setdefault(entry["pass"], {})
                found[entry["criterion"]] = collect_criterion(run, request_json, response, entry["criterion"])
                if found.keys() == set(CRITERIA):
                    collect(pass_dir, None, merge_criteria(pass_dir, request_json, found))
                execution["returned_model_version"] = response.get("modelVersion")
            else:
                execution["returned_model_version"] = collect(run, response)
            execution["usage_metadata"] = response.get("usageMetadata")
            execution["status"] = "completed"
        except Exception as error:
            execution["status"] = "failed"
            execution["error_type"] = type(error).__name__
            raise
        finally:
            execution["finished_at_utc"] = timestamp()
            (run / "execution.json").write_text(json.dumps(execution, indent=2) + "\n")
        print(f"Completed {entry['directory']}: {execution['returned_model_version']}", flush=True)
    protocol["status"] = "completed"
    (output / "protocol.json").write_text(json.dumps(protocol, ensure_ascii=False, indent=2) + "\n")
    aggregate(output, protocol)
    print(f"All passes complete. See {output / 'aggregate_summary.md'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run", "aggregate"))
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--model", default="gemini-3.5-flash-lite")
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--key-file", type=Path, default=DEFAULT_KEY)
    parser.add_argument("--per-criterion", action="store_true",
                        help="send one request per criterion instead of rating all three together")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare(args.output, args.model, args.temperature, args.per_criterion)
        elif args.command == "run":
            execute(args.output, args.key_file)
        else:
            aggregate(args.output, json.loads((args.output / "protocol.json").read_text()))
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
