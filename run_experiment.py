"""Generate a blinded packet and summarize completed SPECS-informed ratings."""

import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from statistics import mean, median

from love_letter_generator import (
    EXAMPLES_PATH,
    MAX_ATTEMPTS,
    PASSING_SCORE,
    TONES,
    build_model,
    compare_letters,
    fitness,
    read_examples,
)

PROJECT = Path(__file__).resolve().parent
CRITERIA = ("originality", "domain_competence", "value")
SCENARIO_FIELDS = (
    "scenario_id", "context", "recipient", "sender", "memory", "tone", "memory_theme", "seed"
)
RATER_FIELDS = ("packet_id", "letter_id", "context", "tone", "memory", "letter")
KEY_FIELDS = (
    "packet_id", "letter_id", "scenario_id", "trial_id", "algorithm", "seed",
    "candidate", "memory_theme", "reflection_theme", "fitness"
)
SHUFFLE_SEED = 2026
DEFAULT_REPEATS = 3


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return [
            row for row in csv.DictReader(file)
            if any(isinstance(value, str) and value.strip() for value in row.values())
        ]


def write_rows(path, fields, rows, *, mode="w"):
    with path.open(mode, encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fields)
        writer.writeheader()
        writer.writerows(rows)


def read_scenarios(path):
    rows = read_rows(path)
    if not rows:
        raise ValueError("Provide at least one scenario.")
    seen = set()
    for line, row in enumerate(rows, start=2):
        if any(not (row.get(field) or "").strip() for field in SCENARIO_FIELDS):
            raise ValueError(f"Scenario row {line} has a missing field.")
        for field in SCENARIO_FIELDS:
            row[field] = row[field].strip()
        if row["scenario_id"] in seen:
            raise ValueError(f"Duplicate scenario ID: {row['scenario_id']}")
        seen.add(row["scenario_id"])
        if row["tone"] not in TONES:
            raise ValueError(f"Scenario row {line} must use one of {', '.join(TONES)}.")
        row["seed"] = int(row["seed"])
        row["memory"] = row["memory"].rstrip(".!?").strip()
        if not row["memory"]:
            raise ValueError(f"Scenario row {line} needs a memory clause.")
    if len({row["seed"] for row in rows}) != len(rows):
        raise ValueError("Give each scenario its own starting seed.")
    return rows


def generate_packet(
    scenario_path, output, max_attempts, repeats=DEFAULT_REPEATS, examples_path=EXAMPLES_PATH
):
    if max_attempts < 1:
        raise ValueError("--max-attempts must be at least 1.")
    if repeats < 1:
        raise ValueError("--repeats must be at least 1.")
    scenarios = read_scenarios(scenario_path)
    examples = read_examples(examples_path)
    model = build_model(examples)
    drafts = []
    missing = []
    same = []
    attempts = []
    for scenario in scenarios:
        tone = scenario["tone"]
        scenario_id = scenario["scenario_id"]
        if tone not in model:
            raise ValueError(f"Scenario {scenario_id}: no source examples for {tone!r}.")
        memory_theme = scenario["memory_theme"]
        seeds = Random(scenario["seed"])
        for repeat in range(1, repeats + 1):
            seed = seeds.getrandbits(64)
            trial_id = f"{scenario_id}-T{repeat:02d}"
            baseline, selected = compare_letters(
                model[tone], scenario["memory"], memory_theme, seed, max_attempts
            )
            pair = [("4", baseline, 1)]
            if selected is None:
                missing.append(trial_id)
            else:
                draft, attempt = selected
                attempts.append(attempt)
                pair.append(("5", draft, attempt))
                if attempt == 1:
                    same.append(trial_id)

            for algorithm, draft, attempt in pair:
                drafts.append({
                    "scenario_id": scenario_id,
                    "trial_id": trial_id,
                    "seed": seed,
                    "context": scenario["context"],
                    "tone": tone,
                    "memory": scenario["memory"],
                    "memory_theme": memory_theme,
                    "reflection_theme": draft.reflection.theme,
                    "letter": draft.render(scenario["recipient"], scenario["sender"]),
                    "algorithm": algorithm,
                    "candidate": attempt,
                    "fitness": fitness(draft, memory_theme),
                })

    source_text = "\n\n".join(
        f"Example {index} ({example.tone})\n"
        f"{example.opening} {example.reflection} {example.closing}"
        for index, example in enumerate(examples, start=1)
    )
    rng = Random(SHUFFLE_SEED)
    rng.shuffle(drafts)
    packet_content = json.dumps([max_attempts, source_text, drafts], sort_keys=True)
    packet_id = sha256(packet_content.encode("utf-8")).hexdigest()[:16]
    for index, draft in enumerate(drafts, start=1):
        draft["packet_id"] = packet_id
        draft["letter_id"] = f"L{index:02d}"

    # An existing packet may already have ratings associated with it.
    output.mkdir(parents=True, exist_ok=False)
    write_rows(output / "blind_letters.csv", RATER_FIELDS + CRITERIA + ("notes",), (
        {key: draft[key] for key in RATER_FIELDS} for draft in drafts
    ))
    write_rows(output / "private_key.csv", KEY_FIELDS, (
        {key: draft[key] for key in KEY_FIELDS} for draft in drafts
    ))
    (output / "inspiring_letters.txt").write_text(source_text + "\n", encoding="utf-8")

    diagnostics = [
        "# Generation diagnostics",
        "",
        f"- Packet ID \x60{packet_id}\x60",
        f"- Memory themes {', '.join(sorted({s['memory_theme'] for s in scenarios}))}",
        f"- Scenarios {len(scenarios)} with {repeats} trials each",
        f"- Complete Algorithm 4 / 5 pairs {len(attempts)} out of {len(scenarios) * repeats}",
        f"- Algorithm 5 threshold {PASSING_SCORE} on a 0/1 scale,"
        f" with up to {max_attempts} candidates per trial",
        f"- Missing Algorithm 5 output {', '.join(missing) or 'none'}",
        f"- Identical letters within a pair {', '.join(same) or 'none'}",
    ]
    if attempts:
        diagnostics.append(
            f"- Algorithm 5 acceptance on candidate {min(attempts)} to {max(attempts)} "
            f"(median {median(attempts):g})"
        )
    (output / "generation_diagnostics.md").write_text(
        "\n".join(diagnostics) + "\n", encoding="utf-8"
    )
    print(f"Wrote {len(drafts)} letters to {output}")


def load_ratings(path, packet_ids):
    scores = {}
    for line, row in enumerate(read_rows(path), start=2):
        letter_id = row.get("letter_id")
        if letter_id not in packet_ids or row.get("packet_id") != packet_ids[letter_id]:
            raise ValueError(f"{path}, row {line}: letter or packet ID does not match the key.")
        if letter_id in scores:
            raise ValueError(f"{path}, row {line}: duplicate letter ID {letter_id}.")
        try:
            values = [int(row.get(name) or "") for name in CRITERIA]
        except ValueError:
            raise ValueError(f"{path}, row {line}: enter whole-number ratings from 1 to 5.") from None
        if not all(1 <= value <= 5 for value in values):
            raise ValueError(f"{path}, row {line}: ratings must be from 1 to 5.")
        scores[letter_id] = dict(zip(CRITERIA, values))
    if scores.keys() != packet_ids.keys():
        raise ValueError(f"{path}: rate each letter, including identical letters.")
    return scores


def summarize(key_path, rating_paths, rater_kind="human"):
    key = read_rows(key_path)
    packet_ids = {row["letter_id"]: row["packet_id"] for row in key}
    if not key or len(packet_ids) != len(key) or len(set(packet_ids.values())) != 1:
        raise ValueError("Use the intact private_key.csv from a single packet.")
    themes = {row["scenario_id"]: row["memory_theme"] for row in key}
    trials = {}
    for row in key:
        scenario, seed = row["scenario_id"], row["seed"]
        trial_scenario, trial_seed, pair = trials.setdefault(row["trial_id"], (scenario, seed, {}))
        algorithm = row["algorithm"]
        if (trial_scenario, trial_seed) != (scenario, seed) or algorithm not in {"4", "5"}:
            raise ValueError("Use the intact private_key.csv from the experiment.")
        if algorithm in pair:
            raise ValueError(f"Duplicate Algorithm {algorithm} letter in trial {row['trial_id']}.")
        pair[algorithm] = row["letter_id"]
    scenarios = {}
    for scenario, _, pair in trials.values():
        if set(pair) == {"4", "5"}:
            scenarios.setdefault(scenario, []).append(pair)
    if not scenarios:
        raise ValueError("The packet has no complete pairs to compare.")
    if len({path.resolve() for path in rating_paths}) != len(rating_paths):
        raise ValueError("Pass each reader's completed sheet once.")
    readers = [load_ratings(path, packet_ids) for path in rating_paths]

    completed_pairs = sum(len(pairs) for pairs in scenarios.values())
    print("# SPECS-informed ratings")
    rater_label = "AI evaluator(s)" if rater_kind == "llm" else "reader(s)"
    print(
        f"\n{len(readers)} {rater_label}, {completed_pairs} complete pairs out of {len(trials)} trials"
        f" across {len(scenarios)} scenarios with complete pairs."
    )
    print("\nScores range from 1 to 5. Differences are Algorithm 5 minus Algorithm 4.")
    print("The overall result gives each scenario equal weight.")
    print("\n| Component | Algorithm 4 mean | Algorithm 5 mean | Mean paired difference |")
    print("|---|---:|---:|---:|")
    differences = {}
    for name in CRITERIA:
        baseline_means = {}
        filtered_means = {}
        for scenario, pairs in scenarios.items():
            baseline_means[scenario] = mean(
                reader[pair["4"]][name] for pair in pairs for reader in readers
            )
            filtered_means[scenario] = mean(
                reader[pair["5"]][name] for pair in pairs for reader in readers
            )
        differences[name] = {
            scenario: filtered_means[scenario] - baseline_means[scenario]
            for scenario in scenarios
        }
        print(
            f"| {name.replace('_', ' ').title()} | {mean(baseline_means.values()):.2f} | "
            f"{mean(filtered_means.values()):.2f} | {mean(differences[name].values()):+.2f} |"
        )
    print("\n| Memory theme | Scenarios | Originality diff. | Domain competence diff. | Value diff. |")
    print("|---|---:|---:|---:|---:|")
    for theme in sorted(set(themes[s] for s in scenarios)):
        group = [s for s in scenarios if themes[s] == theme]
        values = " | ".join(f"{mean(differences[name][s] for s in group):+.2f}" for name in CRITERIA)
        print(f"| {theme} | {len(group)} | {values} |")
    print("\n| Scenario | Complete pairs | Originality diff. | Domain competence diff. | Value diff. |")
    print("|---|---:|---:|---:|---:|")
    for scenario in sorted(scenarios):
        values = " | ".join(f"{differences[name][scenario]:+.2f}" for name in CRITERIA)
        print(f"| {scenario} | {len(scenarios[scenario])} | {values} |")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser("generate", help="write a blinded evaluation packet")
    generate.add_argument("--scenarios", type=Path, default=PROJECT / "scenarios.csv")
    generate.add_argument("--examples", type=Path, default=EXAMPLES_PATH)
    generate.add_argument("--output", type=Path, default=PROJECT / "results" / "run01")
    generate.add_argument("--max-attempts", type=int, default=MAX_ATTEMPTS)
    generate.add_argument("--repeats", type=int, default=DEFAULT_REPEATS)

    report = commands.add_parser("summarize", help="join completed ratings to their key")
    report.add_argument("--key", type=Path, required=True)
    report.add_argument("--ratings", type=Path, nargs="+", required=True)
    report.add_argument("--rater-kind", choices=("human", "llm"), default="human")

    args = parser.parse_args()
    try:
        if args.command == "generate":
            generate_packet(args.scenarios, args.output, args.max_attempts, args.repeats, args.examples)
        else:
            summarize(args.key, args.ratings, args.rater_kind)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
