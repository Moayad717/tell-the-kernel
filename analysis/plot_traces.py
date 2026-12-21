"""Checks, summary and plots for every recorder run of a phase.

Writes to experiments/<phase>/results/:
  trace_checks.md            every check of every run
  trace_summary.csv          one row per run
  per_token_<model>_<cap>.png  read per token and call time across the run
For runs with a page trace (--trace-pages), also:
  staircase_<model>_<cap>.png   page events of a few steady decode tokens, by file offset and by order of use
  trace_tokens_<model>_<cap>.csv  per token: bytes added, evicted and kept, cache size, fault order
  kept_<model>_<cap>.csv        per tensor: share kept in cache through a token, reads per token
  kept_hist_<model>_<cap>.csv   how much of the model was kept through what share of the tokens
  kept_<model>.png              share kept against the order of use, one line per cap
  age_<model>_<cap>.csv         evicted MiB per token by time since the page was last used
  ahead_<model>_<cap>.csv       added MiB per token by distance ahead of the read front
  age_<model>.png               time since last use of evicted pages, one line per cap
  by_offset_<model>_<cap>.csv   per 1 MiB of the file: age at eviction, share kept, reads
  by_slot_<model>_<cap>.csv     age at eviction by page place inside a 128 KiB window
  evictors_<model>_<cap>.csv    evicted MiB per token by thread: the model's own threads or kernel threads
  folios_<model>_<cap>.csv      add and evict events by length (folio size), age at eviction per size
  heat_<model>_<cap>.csv/.png   evicted MiB per decode token and bin of the order of use
  experts_<model>_<cap>.csv     MoE only: KiB read and evicted per token, layer and expert

Large traces are read in chunks by pagetrace.py, so the laptop does not run out of memory.

Run
  python analysis/plot_traces.py --experiment page-traces
"""

import argparse
import glob
import os
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(__file__))
from tracelib import MIB, check_run, load_run, summarize  # noqa: E402
import pagetrace  # noqa: E402

BLUE, ORANGE, MUTED, GRID, INK = '#2a78d6', '#eb6834', '#6b6a64', '#e6e5df', '#1f1f1e'
CAP_COLORS = ['#2a78d6', '#eb6834', '#3a9e5c', '#8a5cc2']
plt.rcParams.update({'font.size': 8.5, 'axes.spines.top': False, 'axes.spines.right': False,
                     'axes.edgecolor': MUTED, 'xtick.color': MUTED, 'ytick.color': MUTED})


def short(model):
    return model.split('.gguf')[0].split('.Q')[0].split('-Q')[0]


def cap_mib(cap):
    digits = ''.join(c for c in cap if c.isdigit())
    return int(digits) if digits else 0


def use_position(tmap, offsets):
    """Offset of each event in MiB if the tensors were laid out in the order of use."""
    order = np.argsort(tmap['rank'], kind='stable')
    size = tmap['end'] - tmap['start']
    cum = np.zeros(len(size), dtype=np.int64)
    cum[order] = np.r_[0, np.cumsum(size[order])[:-1]]
    t = pagetrace.tensor_of(tmap, offsets)
    pos = np.where(t >= 0, cum[np.clip(t, 0, None)] + offsets - tmap['start'][np.clip(t, 0, None)], -1)
    return pos / MIB


def plot_per_token(run, out):
    dec = [r for r in run['per_token'] if r['phase'] == 'decode']
    x = [r['token_index'] for r in dec]
    fig, (a, b) = plt.subplots(2, 1, figsize=(6.4, 3.8), dpi=200, sharex=True)
    a.plot(x, [r['bytes_read'] / MIB for r in dec], color=BLUE, lw=1)
    a.set_ylabel('Read per token (MiB)')
    b.plot(x, [r['latency_ns'] / 1e9 for r in dec], color=ORANGE, lw=1)
    b.set_ylabel('Call time (s)')
    b.set_xlabel('Token')
    for ax in (a, b):
        ax.grid(True, color=GRID, lw=0.6)
        ax.set_ylim(bottom=0)
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def plot_staircase(run, events, tmap, tokens, out):
    """Page events of the given decode tokens. Left: file offset. Right: position in the order of use."""
    rows = {r['token_index']: r for r in run['per_token']}
    ev = events[events['token_index'].isin(tokens)]
    if ev.empty:
        return False
    t0 = rows[min(tokens)]['start_ns']
    panels = 2 if tmap else 1
    fig, axes = plt.subplots(1, panels, figsize=(6.4 if panels == 1 else 9.6, 3.6), dpi=200, squeeze=False)
    style = {'mmap_fault': (MUTED, 'mapping touched', 0.4), 'add': (BLUE, 'read into cache', 0.8),
             'evict': (ORANGE, 'evicted', 0.8)}
    for k, ax in enumerate(axes[0]):
        for kind, (c, label, alpha) in style.items():
            e = ev[ev['kind'] == kind]
            if e.empty:
                continue
            off = e['file_offset'].to_numpy()
            y = off / MIB if k == 0 else use_position(tmap, off)
            ax.scatter((e['timestamp_ns'].to_numpy() - t0) / 1e9, y, s=1.2, color=c, label=label,
                       linewidths=0, alpha=alpha, rasterized=True)
        for t in tokens:
            if t in rows:
                ax.axvline((rows[t]['end_ns'] - t0) / 1e9, color=GRID, lw=0.8)
        ax.set_xlabel('Time (s), grey lines are token ends')
        ax.set_ylim(bottom=0)
        ax.grid(False)
    axes[0][0].set_ylabel('File offset (MiB)')
    if tmap:
        axes[0][0].set_title('In file order', fontsize=8.5, color=INK)
        axes[0][1].set_ylabel('Position in the order of use (MiB)')
        axes[0][1].set_title('In the order the model uses the weights', fontsize=8.5, color=INK)
        for layer in range(0, tmap['n_layers'], 5):
            m = tmap['layer'] == layer
            if m.any():
                off = tmap['start'][m].min()
                axes[0][0].axhline(off / MIB, color=GRID, lw=0.5, ls=':')
                axes[0][0].text(0.005, off / MIB, f'L{layer}', fontsize=6, color=MUTED, va='bottom',
                                   transform=axes[0][0].get_yaxis_transform())
    axes[0][-1].legend(frameon=False, markerscale=6, fontsize=7, loc='lower right')
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)
    return True


def plot_kept(tables, out):
    """Share of each tensor kept through a steady decode token, along the order of use."""
    fig, ax = plt.subplots(figsize=(6.4, 3.2), dpi=200)
    for i, (cap, tab) in enumerate(sorted(tables.items(), key=lambda x: -cap_mib(x[0]))):
        t = tab.sort_values('use_rank')
        x = np.r_[0, np.cumsum(t['mib'].to_numpy())[:-1]]
        ax.step(x, t['kept_share'], where='post', color=CAP_COLORS[i % len(CAP_COLORS)], lw=1, label=f'{cap_mib(cap)} MiB cap')
    ax.set_xlabel('Position in the order of use (MiB), embeddings first, output last')
    ax.set_ylabel('Share kept through a token')
    ax.set_ylim(0, 1.02)
    ax.grid(True, color=GRID, lw=0.6)
    ax.legend(frameon=False, fontsize=7)
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def plot_ages(tables, out):
    """Evicted MiB per token against how long ago the page was used (MiB of the order of use)."""
    fig, ax = plt.subplots(figsize=(6.4, 3.2), dpi=200)
    for i, (cap, tab) in enumerate(sorted(tables.items(), key=lambda x: -cap_mib(x[0]))):
        ax.step(tab['age_from_mib'], tab['evicted_mib_per_token'], where='post',
                color=CAP_COLORS[i % len(CAP_COLORS)], lw=1, label=f'{cap_mib(cap)} MiB cap')
    ax.set_xlabel('Used this long ago when evicted (MiB of the order of use)')
    ax.set_ylabel('Evicted per token (MiB per 4 MiB)')
    ax.set_ylim(bottom=0)
    ax.grid(True, color=GRID, lw=0.6)
    ax.legend(frameon=False, fontsize=7)
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def plot_heat(heat, model_mib, out, title):
    """Evicted MiB per token (rows) and bin of the order of use (columns)."""
    fig, ax = plt.subplots(figsize=(6.4, 3.4), dpi=200)
    im = ax.imshow(heat.to_numpy(), aspect='auto', origin='lower', cmap='Blues', interpolation='nearest',
                   extent=(0, model_mib, heat.index.min() - 0.5, heat.index.max() + 0.5))
    ax.set_xlabel('Position in the order of use (MiB)')
    ax.set_ylabel('Decode token')
    ax.set_title(title, fontsize=8.5, color=INK)
    cb = fig.colorbar(im, ax=ax, pad=0.02)
    cb.set_label('Evicted (MiB per bin)', fontsize=7)
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--experiment', default='page-traces')
    ap.add_argument('--root', default='experiments')
    ap.add_argument('--tokens', type=int, default=3, help='decode tokens shown in the staircase')
    ap.add_argument('--steady-from', type=int, default=10, help='first token counted as steady state')
    ap.add_argument('--only', default='', help='only runs whose folder name contains this text')
    ap.add_argument('--max-page-mib', type=float, default=50, help='larger page traces are read in chunks')
    a = ap.parse_args()
    data = os.path.join(a.root, a.experiment, 'data')
    results = os.path.join(a.root, a.experiment, 'results')
    os.makedirs(results, exist_ok=True)
    folders = sorted(d for d in glob.glob(os.path.join(data, '*'))
                     if os.path.exists(os.path.join(d, 'per_token.csv')) and a.only in os.path.basename(d))
    if not folders:
        sys.exit(f'no runs with per_token.csv in {data}')

    lines = ['# Trace checks', '', f'Experiment: {a.experiment}. Made by analysis/plot_traces.py.', '']
    summary, kept_tables, age_tables = [], {}, {}
    failed = 0
    for f in folders:
        run = load_run(f, a.max_page_mib)
        name = short(run['model']).lower()
        dec = [r['token_index'] for r in run['per_token'] if r['phase'] == 'decode']
        steady = [t for t in dec if t >= a.steady_from]
        show = (steady or dec)[:a.tokens]
        tmap = pagetrace.load_tensor_map(results, run['model'])
        scanned = None
        if run['pages'] is not None:
            events = pd.DataFrame(run['pages'])
        elif run['page_file'] and tmap:
            print(f'reading {run["run_id"]} page trace in chunks...', flush=True)
            phase = {r['token_index']: r['phase'] for r in run['per_token']}
            windows = {r['token_index']: (r['start_ns'], r['end_ns']) for r in run['per_token']}
            group, names = pagetrace.load_expert_groups(results, run['model'], -(-int(tmap['end'].max()) // pagetrace.PAGE))
            scanned = pagetrace.scan(run['page_file'], tmap, lambda t: phase.get(t, 'decode'),
                                     keep_tokens=show, steady_from=a.steady_from, windows=windows,
                                     page_group=group)
            events = scanned['events']
        else:
            events = None

        checks = check_run(run, scanned)
        lines += [f'## {run["run_id"]}', '', '| Check | Result | Detail |', '|---|---|---|']
        for cname, ok, detail in checks:
            res = 'n/a' if ok is None else ('ok' if ok else 'FAIL')
            failed += ok is False
            lines.append(f'| {cname} | {res} | {detail} |')
        lines.append('')
        s = summarize(run)
        if scanned is not None:
            tok = scanned['tokens']
            st = tok[(tok['phase'] == 'decode') & (tok['token_index'] >= a.steady_from)]
            s.update({'cache_mib': round(st['resident_bytes'].mean() / MIB, 1),
                      'kept_mib_per_token': round(st['kept_bytes'].mean() / MIB, 1),
                      'kept_again_mib_per_token': round(st['kept_again_bytes'].mean() / MIB, 1),
                      'evict_mib_per_token': round(st['evict_bytes'].mean() / MIB, 1),
                      'evict_unused_mib_per_token': round(st['evict_unused_bytes'].mean() / MIB, 1),
                      'evict_unused_behind_mib_per_token': round(st['evict_unused_behind_bytes'].mean() / MIB, 1),
                      'evict_by_model_share': round(st['evict_by_model_bytes'].sum() / max(st['evict_bytes'].sum(), 1), 4),
                      'evict_overlap': round(st['evict_overlap'].mean(), 4),
                      'add_far_ahead_mib_per_token': round(st['add_far_ahead_bytes'].mean() / MIB, 1),
                      'fault_forward': round(st['fault_forward'].mean(), 4),
                      'fault_rho': round(st['fault_rho'].mean(), 4),
                      'fault_threads': int(st['threads'].max()) if len(st) else 0})
            tok.to_csv(pagetrace.result_path(results, f'trace_tokens_{name}_{run["cap"]}.csv'), index=False)
            pagetrace.kept_histogram(scanned).to_csv(pagetrace.result_path(results, f'kept_hist_{name}_{run["cap"]}.csv'), index=False)
            tab = pagetrace.tensor_table(scanned, tmap)
            tab.to_csv(pagetrace.result_path(results, f'kept_{name}_{run["cap"]}.csv'), index=False)
            kept_tables.setdefault(name, {})[run['cap']] = tab
            ages = pagetrace.age_table(scanned)
            ages.to_csv(pagetrace.result_path(results, f'age_{name}_{run["cap"]}.csv'), index=False)
            pagetrace.ahead_table(scanned).to_csv(pagetrace.result_path(results, f'ahead_{name}_{run["cap"]}.csv'), index=False)
            pagetrace.offset_table(scanned).to_csv(pagetrace.result_path(results, f'by_offset_{name}_{run["cap"]}.csv'), index=False)
            pagetrace.slot_table(scanned).to_csv(pagetrace.result_path(results, f'by_slot_{name}_{run["cap"]}.csv'), index=False)
            pagetrace.evictor_table(scanned).to_csv(pagetrace.result_path(results, f'evictors_{name}_{run["cap"]}.csv'), index=False)
            pagetrace.folio_table(scanned).to_csv(pagetrace.result_path(results, f'folios_{name}_{run["cap"]}.csv'), index=False)
            heat = pagetrace.heat_table(scanned)
            heat.to_csv(pagetrace.result_path(results, f'heat_{name}_{run["cap"]}.csv'))
            plot_heat(heat, scanned['model_bytes'] / MIB, pagetrace.result_path(results, f'heat_{name}_{run["cap"]}.png'),
                      f'{short(run["model"])}, {cap_mib(run["cap"])} MiB cap: evicted per token')
            if names is not None:
                pagetrace.group_table(scanned, names).to_csv(pagetrace.result_path(results, f'experts_{name}_{run["cap"]}.csv'),
                                                             index=False)
            age_tables.setdefault(name, {})[run['cap']] = ages
        summary.append(s)
        plot_per_token(run, pagetrace.result_path(results, f'per_token_{name}_{run["cap"]}.png'))
        if events is not None and plot_staircase(run, events, tmap, show,
                                                 pagetrace.result_path(results, f'staircase_{name}_{run["cap"]}.png')):
            print(f'staircase: {run["run_id"]}')
        print(f'{short(run["model"]):<22} {s["tok_per_s"]:>6} tok/s  {s["read_mib_per_token"]:>8} MiB/token  '
              f'{s["faults_per_token"]:>9} faults/token  {s["kib_per_fault"]:>6} KiB/fault')

    for name, tables in kept_tables.items():
        plot_kept(tables, pagetrace.result_path(results, f'kept_{name}.png'))
    for name, tables in age_tables.items():
        plot_ages(tables, pagetrace.result_path(results, f'age_{name}.png'))
    if a.only:
        print(f'{len(folders)} runs, {failed} failed checks, trace_checks.md and trace_summary.csv left as they were (--only)')
        return
    with open(pagetrace.result_path(results, 'trace_checks.md'), 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')
    pd.DataFrame(summary).to_csv(pagetrace.result_path(results, 'trace_summary.csv'), index=False)
    print(f'{len(folders)} runs, {failed} failed checks, details in {results}/trace_checks.md')


if __name__ == '__main__':
    main()
