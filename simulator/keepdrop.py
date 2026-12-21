"""Settings for drop behind and fetch ahead in the decode loop (, for ).

dropbehind.py drops pages only when the cache is full, which llama.cpp cannot see. The version
Can build keeps a fixed set, the first K MiB of the order of use, drops every other unit
(one tensor or one layer) right after the model has used it, and fetches the next A MiB before
the model gets there. Every page outside the kept set is read once per token, so the reads are
the loop minus K whatever pages are kept. The largest tensor (output.weight, used last) would
need room for all of it at once if it were streamed, so with --keep-big it goes in the kept set
first and the rest of K is taken from the start of the order of use. K has to leave room in the cache for the unit in use and the pages fetched
ahead, or Linux reclaims on its own and may take kept pages:

  K = cache - peak window - headroom

where the peak window is the most pages outside the kept set that are in cache at one time. This
script replays the policy on the order of use, finds the peak window for each unit and A, sets K
and checks that the cache is never overrun. Speed comes from a timed replay with the trace study fit
(time = compute + b x MiB read): the model walks the loop at compute / loop per MiB, one disk
queue reads pages at b per MiB in the order asked, and the model waits for a page that is not in
yet. Without fetch ahead this is exactly compute + b x read. With it, a read starts when the
model is A MiB before the page, so it can overlap compute only as far as A allows.

Writes results/simulator/keepdrop_<model>.csv and keepdrop_<model>.png.

Run
  python simulator/keepdrop.py --model tinyllama --cache-mib 522.7 407.2 279.5 --label 577 450 322 --compute-s 0.1215 --ms-per-mib 0.684
"""

import argparse
import csv
import os
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import replay as rp  # noqa: E402

INK, MUTED, GRID, BLUE, ORANGE, GREEN = '#1f1f1e', '#6b6a64', '#e6e5df', '#2a78d6', '#eb6834', '#3a9e5c'
plt.rcParams.update({'font.size': 8, 'axes.spines.top': False, 'axes.spines.right': False,
                     'axes.edgecolor': MUTED, 'xtick.color': MUTED, 'ytick.color': MUTED})


def stream_units(tmap, page_kib, threads, unit):
    """Stream of pages in order of use and the unit (tensor or layer) of each position."""
    g = page_kib * 1024
    stream = rp.build_stream(tmap, page_kib, threads)
    t = rp.pagetrace.tensor_of(tmap, np.array(stream, dtype=np.int64) * g)
    t = np.where(t >= 0, t, 0)
    u = t if unit == 'tensor' else tmap['layer'][t]
    # neighbour tensors can share a page, so a unit is one run of equal values in the stream
    return stream, np.cumsum(np.r_[0, np.diff(u) != 0])


def keep_set(stream, unit, keep_pages, big):
    """The first keep_pages of the order of use, or with big the largest unit first."""
    if not big:
        return set(stream[:keep_pages])
    largest = np.bincount(unit).argmax()
    first = [p for i, p in enumerate(stream) if unit[i] == largest]
    if len(first) > keep_pages:
        return set()
    rest = [p for i, p in enumerate(stream) if unit[i] != largest]
    return set(first) | set(rest[:keep_pages - len(first)])


def replay(stream, unit, keep_pages, ahead, tokens=3, big=False, c_page=0.0, b_page=0.0):
    """Reads per token, peak pages in cache, peak pages outside the kept set and the time of one
    token, all from the last token. c_page and b_page are compute and read time per page."""
    n = len(stream)
    keep = keep_set(stream, unit, keep_pages, big)
    res, by_unit, ready = set(keep), {}, {}
    pos_unit = {p: unit[i] for i, p in enumerate(stream)}
    peak, peak_out, reads = len(res), 0, 0
    now = disk = 0.0
    hi = -1                                                 # furthest place in the loop fetched so far
    for tok in range(tokens):
        reads, t0 = 0, now
        for i, p in enumerate(stream):
            while hi < tok * n + i + ahead:
                hi += 1
                q = stream[hi % n]
                if q not in res:
                    res.add(q)
                    reads += 1
                    disk = max(disk, now) + b_page          # one queue, reads in the order asked
                    ready[q] = disk
                    if q not in keep:
                        by_unit.setdefault(pos_unit[q], set()).add(q)
            now = max(now, ready.pop(p, now)) + c_page     # wait for the page, then compute on it
            peak = max(peak, len(res))
            peak_out = max(peak_out, len(res) - len(keep))
            if i == n - 1 or unit[i + 1] != unit[i]:
                for q in by_unit.pop(unit[i], ()):     # the unit is done, drop it
                    res.discard(q)
    return reads, peak, peak_out, now - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--model', default='tinyllama')
    ap.add_argument('--results', default=os.path.join('experiments', 'page-traces', 'results'))
    ap.add_argument('--out', default=os.path.join('experiments', 'simple-fixes', 'results'))
    ap.add_argument('--cache-mib', type=float, nargs='+', required=True, help='page cache of the model at each cap')
    ap.add_argument('--label', nargs='+', required=True)
    ap.add_argument('--compute-s', type=float, required=True)
    ap.add_argument('--ms-per-mib', type=float, required=True)
    ap.add_argument('--page-kib', type=int, default=64)
    ap.add_argument('--threads', type=int, default=6)
    ap.add_argument('--ahead-mib', type=float, nargs='+', default=[0, 1, 4, 8, 16, 32])
    ap.add_argument('--headroom-mib', type=float, default=16, help='left free for readahead and other reclaim')
    ap.add_argument('--keep', nargs='+', default=['start', 'big'], help='start: first K of the order of use, '
                    'big: the largest tensor first, then the start')
    a = ap.parse_args()
    path = rp.pagetrace.result_path(a.results, f'tensor_map_{a.model}.csv')
    model_file = next(csv.DictReader(open(path, encoding='utf-8')))['model']
    tmap = rp.pagetrace.load_tensor_map(a.results, model_file)
    pm = a.page_kib / 1024
    c, b = a.compute_s, a.ms_per_mib / 1000
    rows = []
    for keep, unit in [(k, u) for k in a.keep for u in ('tensor', 'layer')]:
        big = keep == 'big'
        stream, units = stream_units(tmap, a.page_kib, a.threads, unit)
        loop_mib = len(stream) * pm
        sizes = np.bincount(units) * pm
        for am in a.ahead_mib:
            ahead = int(round(am / pm))
            # window with only the largest unit kept (or nothing), more kept pages can only shrink it
            _, _, window, _ = replay(stream, units, int(sizes.max() / pm) + 1 if big else 0, ahead, tokens=2, big=big)
            for lab, cmib in zip(a.label, a.cache_mib):
                cap = int(cmib / pm)
                k = max(0, cap - window - int(a.headroom_mib / pm))
                reads, peak, _, t = replay(stream, units, k, ahead, big=big, c_page=c / len(stream), b_page=b * pm)
                read_mib = reads * pm
                rows.append({'run': lab, 'cache_mib': cmib, 'keep': keep, 'unit': unit, 'largest_unit_mib': round(sizes.max(), 1),
                             'units_per_token': len(sizes), 'ahead_mib': am, 'window_mib': round(window * pm, 1),
                             'keep_mib': round(k * pm, 1), 'keep_share': round(k / len(stream), 3),
                             'read_mib_per_token': round(read_mib, 1), 'loop_mib': round(loop_mib, 1),
                             'peak_cache_mib': round(peak * pm, 1), 'fits': peak <= cap,
                             'est_tok_s': round(1 / t, 2)})
                r = rows[-1]
                print(f'{lab:>6} {keep:<5} {unit:<6} ahead {am:>4} window {r["window_mib"]:6.1f} keep {r["keep_mib"]:7.1f} '
                      f'read {r["read_mib_per_token"]:7.1f}  peak {r["peak_cache_mib"]:7.1f}/{cmib}  {r["est_tok_s"]:5.2f} tok/s',
                      flush=True)
    os.makedirs(os.path.join(a.out, 'simulator'), exist_ok=True)
    out = os.path.join(a.out, 'simulator', f'keepdrop_{a.model}.csv')
    with open(out, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    # read per token and speed against the fetch ahead size, one line per cap, tensor units
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.2, 3.0), dpi=200)
    cols = [BLUE, ORANGE, GREEN, INK]
    for i, lab in enumerate(a.label):
        for unit, ls in (('tensor', '-'), ('layer', '--')):
            sel = [r for r in rows if r['run'] == lab and r['unit'] == unit and r['keep'] == a.keep[-1]]
            x = [r['ahead_mib'] for r in sel]
            ax1.plot(x, [r['read_mib_per_token'] for r in sel], ls, marker='o', ms=3, color=cols[i % 4],
                     label=f'{lab} MiB cap, drop per {unit}')
            ax2.plot(x, [r['est_tok_s'] for r in sel], ls, marker='o', ms=3, color=cols[i % 4])
    kept = 'largest tensor, then the start of the order of use' if a.keep[-1] == 'big' else 'start of the order of use'
    fig.suptitle(f'{a.model}, kept set: {kept}', fontsize=8, color=INK)
    ax1.set_ylabel('Read per token (MiB)')
    ax2.set_ylabel('Estimated tokens per second')
    for ax in (ax1, ax2):
        ax.set_xlabel('Fetch ahead (MiB)')
        ax.grid(True, color=GRID, lw=0.6)
        ax.set_axisbelow(True)
        ax.set_ylim(0, ax.get_ylim()[1] * 1.08)
    ax1.legend(frameon=False, fontsize=5.5)
    fig.tight_layout()
    fig.savefig(os.path.join(a.out, 'simulator', f'keepdrop_{a.model}.png'))
    plt.close(fig)
    print(f'wrote {out}')


if __name__ == '__main__':
    main()
