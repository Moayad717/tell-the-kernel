#!/usr/bin/env python3
"""An unrelated page-cache workload for the neighbour test: reads one file over and over,
sequentially, 1 MiB at a time, until it gets SIGTERM, then prints the bytes read and the seconds.
usage: neighbour_reader.py FILE"""
import os
import signal
import sys
import time

stop = False


def handler(*_):
    global stop
    stop = True


signal.signal(signal.SIGTERM, handler)
total, t0 = 0, time.monotonic()
fd = os.open(sys.argv[1], os.O_RDONLY)
while not stop:
    os.lseek(fd, 0, os.SEEK_SET)
    while not stop:
        b = os.read(fd, 1 << 20)
        if not b:
            break
        total += len(b)
print(f"neighbour_bytes={total} neighbour_seconds={time.monotonic() - t0:.2f}", flush=True)
