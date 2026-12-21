"""Generate love letters with Ventura's Algorithms 4 and 5.

Run with Python 3.10 or later: python love_letter_generator.py
The code model uses editable CSV examples and a structured request
(memory, tone, theme label and names). No language model is used.

Source: Ventura (2016), Mere Generation: Essential Barometer or Dated Concept?
Algorithms 4 and 5, PDF page 4:
https://www.computationalcreativity.net/iccc2016/wp-content/uploads/2016/01/Mere-Generation.pdf#page=4
"""

import argparse
from collections import defaultdict
from collections.abc import Iterable
import csv
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from random import Random


EXAMPLES_PATH = Path(__file__).with_name("inspiring_letters.csv")
TONES = ("understated", "expressive", "playful")
PASSING_SCORE = 1
MAX_ATTEMPTS = 256
MEMORY_SLOT = "{memory}"


@dataclass(frozen=True)
class Example:
    example_id: str
    tone: str
    memory: str
    opening: str
    reflection: str
    reflection_theme: str
    closing: str


@dataclass(frozen=True)
class Reflection:
    text: str
    theme: str


@dataclass(frozen=True)
class TonePool:
    openings: tuple[str, ...]
    reflections: tuple[Reflection, ...]
    closings: tuple[str, ...]


@dataclass(frozen=True)
class Draft:
    opening: str
    reflection: Reflection
    closing: str

    def render(self, recipient: str, sender: str) -> str:
        body = " ".join((self.opening, self.reflection.text, self.closing))
        return f"Dear {recipient},\n\n{body}\n\nLove,\n{sender}"


def read_examples(path: Path) -> list[Example]:
    """Load source letters with hand-labelled tone and reflection themes."""
    fields = ("example_id", "tone", "memory", "opening", "reflection", "reflection_theme", "closing")
    examples = []
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as file:
        for line, row in enumerate(csv.DictReader(file), start=2):
            values = {name: (row.get(name) or "").strip() for name in fields}
            if not any(values.values()):
                continue
            if not all(values.values()):
                raise ValueError(f"{path}, row {line}: all example fields are required.")
            example = Example(**values)
            if example.example_id in seen:
                raise ValueError(f"{path}, row {line}: duplicate example ID {example.example_id}.")
            seen.add(example.example_id)
            examples.append(example)
    if not examples:
        raise ValueError(f"{path}: supply at least one source letter with the documented fields.")
    return examples


def build_model(examples: Iterable[Example]) -> dict[str, TonePool]:
    """Abstract source memories and group phrases by requested tone and role."""
    groups = defaultdict(list)
    for example in examples:
        if example.tone not in TONES:
            raise ValueError(f"{example.example_id}: unknown tone {example.tone!r}.")
        if not example.memory or example.opening.count(example.memory) != 1 or MEMORY_SLOT in example.opening:
            raise ValueError(f"{example.example_id}: the marked memory must appear once in the opening.")
        groups[example.tone].append(example)
    return {
        tone: TonePool(
            openings=tuple(item.opening.replace(item.memory, MEMORY_SLOT, 1) for item in items),
            reflections=tuple(Reflection(item.reflection, item.reflection_theme) for item in items),
            closings=tuple(item.closing for item in items),
        )
        for tone, items in groups.items()
    }


def generate_letter(pool: TonePool, memory: str, rng: Random) -> Draft:
    """Assemble one candidate from a single tone pool and fill its memory slot."""
    opening = rng.choice(pool.openings).replace(MEMORY_SLOT, memory, 1)
    return Draft(opening, rng.choice(pool.reflections), rng.choice(pool.closings))


def fitness(draft: Draft, memory_theme: str) -> int:
    """Score one point when the reflection and memory have the same theme."""
    return int(draft.reflection.theme == memory_theme)


def filter_letters(
    candidates: Iterable[Draft], memory_theme: str
) -> tuple[Draft, int] | None:
    """Algorithm 5 returns the first candidate with a matching theme."""
    for attempt, draft in enumerate(candidates, start=1):
        if fitness(draft, memory_theme) >= PASSING_SCORE:
            return draft, attempt
    return None


def compare_letters(
    pool: TonePool, memory: str, memory_theme: str, seed: int, max_attempts: int = MAX_ATTEMPTS
) -> tuple[Draft, tuple[Draft, int] | None]:
    """Give Algorithms 4 and 5 the same candidate sequence."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    rng = Random(seed)
    candidates = (generate_letter(pool, memory, rng) for _ in range(max_attempts))
    baseline = next(candidates)
    selected = filter_letters(chain((baseline,), candidates), memory_theme)
    return baseline, selected


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compare Ventura's Algorithms 4 and 5 on one request."
    )
    parser.add_argument("--recipient", default="Mira")
    parser.add_argument("--sender", default="Chris")
    parser.add_argument("--examples", type=Path, default=EXAMPLES_PATH)
    parser.add_argument(
        "--memory",
        default="you saved me the last slice of cake after my late shift",
        help="a short clause in the sender's voice, without terminal punctuation",
    )
    parser.add_argument("--tone", choices=TONES, default="understated")
    parser.add_argument("--memory-theme", default="care")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-attempts", type=int, default=MAX_ATTEMPTS)
    args = parser.parse_args()

    memory = args.memory.strip().rstrip(".!?").strip()
    memory_theme = args.memory_theme.strip()
    if not memory or not memory_theme:
        parser.error("Supply a memory clause and its theme.")
    try:
        model = build_model(read_examples(args.examples))
        if args.tone not in model:
            raise ValueError(f"The source examples have no phrases for {args.tone!r}.")
        baseline, selected = compare_letters(
            model[args.tone], memory, memory_theme, args.seed, args.max_attempts
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))

    print(f"Algorithm 4 · candidate 1 · theme score {fitness(baseline, memory_theme)}")
    print(baseline.render(args.recipient, args.sender))
    if selected is None:
        print(f"\nAlgorithm 5 · no passing candidate (limit: {args.max_attempts}).")
        return 1
    draft, attempt = selected
    print(f"\nAlgorithm 5 · candidate {attempt} · theme score {fitness(draft, memory_theme)}")
    print(draft.render(args.recipient, args.sender))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
