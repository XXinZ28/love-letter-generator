# Love letter generator (Computational Creativity final project)

Needs Python 3.10 or later and no extra packages.

## Run the generator once

    python love_letter_generator.py

This prints one letter from Algorithm 4 and one from Algorithm 5 for the cake memory used in Section 2 of the report. Run `python love_letter_generator.py --help` to change the memory, tone, theme, names or seed.

## Reproduce the 108 letters

    python run_experiment.py generate --output my_run

This uses `inspiring_letters.csv` (18 examples) and `scenarios.csv` (18 memories, six per theme) and writes `blind_letters.csv`, `private_key.csv`, `generation_diagnostics.md` and `inspiring_letters.txt`. They should be identical to the files in `python_run_outputs/`.

## Summarize a rating pass

    python run_experiment.py summarize --key python_run_outputs/private_key.csv --ratings gemini_evaluation/pass_01/ai_ratings.csv --rater-kind llm

This prints the paired summary for pass 1, the same as `pass_01/paired_summary.md`, including the change for each memory theme. Change `pass_01` to `pass_02` or `pass_03` for the other passes.

## Gemini evaluation

`run_gemini_evaluation.py` prepared and sent the three rating passes (`prepare`, then `run` with a Gemini API key, which is not included). `evaluator_prompt.md` is the rubric. Each `gemini_evaluation/pass_0N` folder keeps the exact API request, the raw API response, the ratings taken from that response and the paired summary. Without an API key, the saved results can be recomputed with

    python run_gemini_evaluation.py aggregate

which rewrites `aggregate_summary.json` and `aggregate_summary.md`, the source of Table 2.

## Per-criterion check

`gemini_evaluation_per_criterion/` repeats the three passes with the same items, order and seeds, but rates each criterion in a separate request using the prompts in `criterion_prompts/`. It was prepared and run with

    python run_gemini_evaluation.py prepare --per-criterion --output gemini_evaluation_per_criterion
    python run_gemini_evaluation.py run --output gemini_evaluation_per_criterion

Each pass folder holds one subfolder per criterion with its request and raw response, and `ai_ratings.csv` combines the three scores. `python run_gemini_evaluation.py aggregate --output gemini_evaluation_per_criterion` recomputes its summary.
