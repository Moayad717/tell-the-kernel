"""Writes analysis/results.ipynb. Run once, then use the notebook."""

import json
from pathlib import Path

cells = []


def md(text):
    cells.append({"cell_type": "markdown", "metadata": {}, "source": text.strip("\n")})


def code(text):
    cells.append({"cell_type": "code", "metadata": {}, "execution_count": None,
                  "outputs": [], "source": text.strip("\n")})


md("""
# Results notebook

Works on any phase folder. Change `EXPERIMENT` in the first cell and Run All.

Reads `experiments/<EXPERIMENT>/results/runs.csv` plus `time.txt` and `run_card.txt` in each run folder.

- `n_tokens` per run: from runs.csv, else the `-n` flag in the run card, else 200.
- Read per run: `read_mib` from runs.csv, else file system inputs in `time.txt`.
- Uncapped peak per model and mode: largest RSS of the `cap none` runs.
- Amplification = read per token / (uncapped peak minus cap). Meaningful in file mode only.

Writes `summary.md`, `summary.csv` and three plots to `experiments/<EXPERIMENT>/results/`.
""")

code("""
import pandas as pd
import matplotlib.pyplot as plt
from runlib import load_experiment, summarize, to_markdown, experiment_dir

EXPERIMENT = 'cliff-and-amplification'   # any folder under experiments/
TAG = 'official'    # only official runs go in tables

runs = load_experiment(EXPERIMENT)
OUT = experiment_dir(EXPERIMENT) / 'results'
summary = summarize(runs, TAG)
print(len(runs), 'runs,', (runs['tag'] == TAG).sum(), TAG)
""")

md("## Checks before reading the numbers")

code("""
checks = runs.groupby(['tag', 'model', 'mode']).agg(
    runs=('run_id', 'count'),
    token_counts=('n_tokens', lambda s: sorted(s.unique())),
    read_from=('read_source', lambda s: sorted(s.unique())),
    failed=('exit_code', lambda s: int((s != 0).sum())),
)
if summary['n_tokens'].nunique() > 1:
    print('WARNING: more than one token count, compare rows with the same n_tokens only')
checks
""")

md("## Summary per model, mode and cap")

code("""
(OUT / 'summary.md').write_text(f'# Summary, {EXPERIMENT}, tag {TAG}\\n\\n' + to_markdown(summary) + '\\n')
summary.to_csv(OUT / 'summary.csv', index=False)
summary.round(2)
""")

md("## Throughput vs cap")

code("""
capped = summary.dropna(subset=['cap_mib'])
fig, ax = plt.subplots(figsize=(6.5, 4))
for (model, mode), g in capped.groupby(['model', 'mode']):
    g = g.sort_values('cap_mib')
    err = [g['tok_s'] - g['tok_min'], g['tok_max'] - g['tok_s']]
    ax.errorbar(g['cap_mib'], g['tok_s'], yerr=err, marker='o', capsize=3, label=f'{model}, {mode}')
ax.set_xlabel('Memory cap (MiB)')
ax.set_ylabel('Decode throughput (tokens/s)')
ax.set_title(f'{EXPERIMENT}, min to max over runs')
ax.invert_xaxis()
ax.grid(alpha=0.3)
ax.legend(fontsize=7)
fig.tight_layout()
fig.savefig(OUT / 'throughput_vs_cap.png', dpi=200)
""")

md("## Faults per token vs cap")

code("""
fig, ax = plt.subplots(figsize=(6.5, 4))
for (model, mode), g in capped.groupby(['model', 'mode']):
    g = g.sort_values('cap_mib')
    ax.plot(g['cap_mib'], g['faults_per_tok'], marker='o', label=f'{model}, {mode}')
ax.set_yscale('log')
ax.set_xlabel('Memory cap (MiB)')
ax.set_ylabel('Major faults per token (log)')
ax.invert_xaxis()
ax.grid(alpha=0.3, which='both')
ax.legend(fontsize=7)
fig.tight_layout()
fig.savefig(OUT / 'faults_vs_cap.png', dpi=200)
""")

md("""
## Eviction amplification (file mode)

Default mode is left out. Its peak includes anonymous memory that goes to swap, so missing is not a fair denominator.
""")

code("""
amp = capped[(capped['mode'] == 'file') & capped['amplification'].notna()]
fig, ax = plt.subplots(figsize=(6.5, 4))
for model, g in amp.groupby('model'):
    g = g.sort_values('cap_mib')
    err = [g['amplification'] - g['amp_min'], g['amp_max'] - g['amplification']]
    ax.errorbar(g['cap_mib'], g['amplification'], yerr=err, marker='o', capsize=3, label=model)
ax.axhline(1, color='grey', ls='--', lw=1)
ax.set_xlabel('Memory cap (MiB)')
ax.set_ylabel('Read per token / missing')
ax.set_ylim(bottom=0)
ax.invert_xaxis()
ax.grid(alpha=0.3)
ax.legend(fontsize=7)
fig.tight_layout()
fig.savefig(OUT / 'amplification_vs_cap.png', dpi=200)
amp[['model', 'cap', 'cap_mib', 'n_tokens', 'read_per_tok', 'missing_mib', 'amplification', 'amp_min', 'amp_max']].round(2)
""")

nb = {
    "cells": cells,
    "metadata": {
        "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
        "language_info": {"name": "python"},
    },
    "nbformat": 4,
    "nbformat_minor": 5,
}
for i, c in enumerate(nb["cells"]):
    c["id"] = f"c{i}"
path = Path(__file__).with_name("results.ipynb")
path.write_text(json.dumps(nb, indent=1))
print("wrote", path)
