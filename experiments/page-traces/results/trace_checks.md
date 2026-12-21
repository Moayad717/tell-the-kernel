# Trace checks

Phase: page-traces. Made by analysis/plot_traces.py.

## 20261023_215841_tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf_cap450mib_file_r1

| Check | Result | Detail |
|---|---|---|
| per_token timestamps never go down | ok |  |
| token_index runs 0, 1, 2 ... with no gap | ok | 201 rows |
| calls do not overlap | ok | timestamp_ns read as the start of the call |
| timestamp_ns is the start of the call, as in the format | ok | start, judged from call overlaps |
| warm-up call labelled warmup, as in the format | FAIL | row 0 was labelled prefill, relabelled warmup (201 rows, llama.cpp counts 200 calls) |
| prefill call time matches llama.cpp prompt eval time | ok | 413.1 ms against 415.4 ms |
| dropped_events is 0 | ok | dropped_events: 0 |
| page events match bytes_read | n/a | no page_reads.csv.gz (run without --trace-pages) |

## 20261023_220209_tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf_cap450mib_file_r2

| Check | Result | Detail |
|---|---|---|
| per_token timestamps never go down | ok |  |
| token_index runs 0, 1, 2 ... with no gap | ok | 201 rows |
| calls do not overlap | ok | timestamp_ns read as the start of the call |
| timestamp_ns is the start of the call, as in the format | ok | start, judged from call overlaps |
| warm-up call labelled warmup, as in the format | FAIL | row 0 was labelled prefill, relabelled warmup (201 rows, llama.cpp counts 200 calls) |
| prefill call time matches llama.cpp prompt eval time | ok | 395.3 ms against 397.8 ms |
| dropped_events is 0 | ok | dropped_events: 0 |
| page events match bytes_read | n/a | no page_reads.csv.gz (run without --trace-pages) |

## 20261023_220502_Qwen3-8B-Q4_K_M.gguf_cap4071mib_file_r1

| Check | Result | Detail |
|---|---|---|
| per_token timestamps never go down | ok |  |
| token_index runs 0, 1, 2 ... with no gap | ok | 101 rows |
| calls do not overlap | ok | timestamp_ns read as the start of the call |
| timestamp_ns is the start of the call, as in the format | ok | start, judged from call overlaps |
| warm-up call labelled warmup, as in the format | FAIL | row 0 was labelled prefill, relabelled warmup (101 rows, llama.cpp counts 100 calls) |
| prefill call time matches llama.cpp prompt eval time | ok | 1315.9 ms against 1318.2 ms |
| dropped_events is 0 | ok | dropped_events: 0 |
| page events match bytes_read | n/a | no page_reads.csv.gz (run without --trace-pages) |

## 20261023_221145_OLMoE-1B-7B-0125-Q4_K_M.gguf_cap1254mib_file_r1

| Check | Result | Detail |
|---|---|---|
| per_token timestamps never go down | ok |  |
| token_index runs 0, 1, 2 ... with no gap | ok | 401 rows |
| calls do not overlap | ok | timestamp_ns read as the start of the call |
| timestamp_ns is the start of the call, as in the format | ok | start, judged from call overlaps |
| warm-up call labelled warmup, as in the format | FAIL | row 0 was labelled prefill, relabelled warmup (401 rows, llama.cpp counts 400 calls) |
| prefill call time matches llama.cpp prompt eval time | ok | 2959.1 ms against 2961.4 ms |
| dropped_events is 0 | ok | dropped_events: 0 |
| page events match bytes_read | n/a | no page_reads.csv.gz (run without --trace-pages) |

## 20261023_222434_tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf_cap577mib_file_r1

| Check | Result | Detail |
|---|---|---|
| per_token timestamps never go down | ok |  |
| token_index runs 0, 1, 2 ... with no gap | ok | 101 rows |
| calls do not overlap | ok | timestamp_ns read as the start of the call |
| timestamp_ns is the start of the call, as in the format | ok | start, judged from call overlaps |
| warm-up call labelled warmup, as in the format | FAIL | row 0 was labelled prefill, relabelled warmup (101 rows, llama.cpp counts 100 calls) |
| prefill call time matches llama.cpp prompt eval time | ok | 353.6 ms against 355.0 ms |
| dropped_events is 0 | ok | dropped_events: 0 |
| page timestamps never go down by more than 1 ms | ok | 27848 rows earlier than the row before, by at most 46 us |
| every page token_index exists in per_token | ok | 0 unknown |
| bytes_read matches the sum of add rows within 0.5%, per token | ok | 1 of 101 tokens exact, worst 0.03%, add rows hold 3.4 MiB more in all, 0.0 MiB of add rows fall between calls |

## 20261023_230132_tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf_cap450mib_file_r3

| Check | Result | Detail |
|---|---|---|
| per_token timestamps never go down | ok |  |
| token_index runs 0, 1, 2 ... with no gap | ok | 121 rows |
| calls do not overlap | ok | timestamp_ns read as the start of the call |
| timestamp_ns is the start of the call, as in the format | ok | start, judged from call overlaps |
| warm-up call labelled warmup, as in the format | FAIL | row 0 was labelled prefill, relabelled warmup (121 rows, llama.cpp counts 120 calls) |
| prefill call time matches llama.cpp prompt eval time | ok | 596.5 ms against 598.6 ms |
| dropped_events is 0 | ok | dropped_events: 0 |
| page timestamps never go down by more than 1 ms | ok | 89115 rows earlier than the row before, by at most 46 us |
| every page token_index exists in per_token | ok | 0 unknown |
| bytes_read matches the sum of add rows within 0.5%, per token | ok | 0 of 121 tokens exact, worst 0.10%, add rows hold 32.7 MiB more in all, 0.0 MiB of add rows fall between calls |

## 20261023_230830_tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf_cap322mib_file_r1

| Check | Result | Detail |
|---|---|---|
| per_token timestamps never go down | ok |  |
| token_index runs 0, 1, 2 ... with no gap | ok | 121 rows |
| calls do not overlap | ok | timestamp_ns read as the start of the call |
| timestamp_ns is the start of the call, as in the format | ok | start, judged from call overlaps |
| warm-up call labelled warmup, as in the format | FAIL | row 0 was labelled prefill, relabelled warmup (121 rows, llama.cpp counts 120 calls) |
| prefill call time matches llama.cpp prompt eval time | ok | 653.4 ms against 656.9 ms |
| dropped_events is 0 | ok | dropped_events: 0 |
| page timestamps never go down by more than 1 ms | ok | 110174 rows earlier than the row before, by at most 111 us |
| every page token_index exists in per_token | ok | 0 unknown |
| bytes_read matches the sum of add rows within 0.5%, per token | ok | 0 of 121 tokens exact, worst 0.12%, add rows hold 42.4 MiB more in all, 0.0 MiB of add rows fall between calls |

## 20261023_231449_Qwen3-8B-Q4_K_M.gguf_cap4071mib_file_r2

| Check | Result | Detail |
|---|---|---|
| per_token timestamps never go down | ok |  |
| token_index runs 0, 1, 2 ... with no gap | ok | 121 rows |
| calls do not overlap | ok | timestamp_ns read as the start of the call |
| timestamp_ns is the start of the call, as in the format | ok | start, judged from call overlaps |
| warm-up call labelled warmup, as in the format | FAIL | row 0 was labelled prefill, relabelled warmup (121 rows, llama.cpp counts 120 calls) |
| prefill call time matches llama.cpp prompt eval time | ok | 2007.0 ms against 2010.0 ms |
| dropped_events is 0 | ok | dropped_events: 0 |
| page timestamps never go down by more than 1 ms | ok | 464446 rows earlier than the row before, by at most 43 us |
| every page token_index exists in per_token | ok | 0 unknown |
| bytes_read matches the sum of add rows within 0.5%, per token | ok | 0 of 121 tokens exact, worst 0.13%, add rows hold 218.7 MiB more in all, 0.0 MiB of add rows fall between calls |

## 20261023_232449_OLMoE-1B-7B-0125-Q4_K_M.gguf_cap1254mib_file_r2

| Check | Result | Detail |
|---|---|---|
| per_token timestamps never go down | ok |  |
| token_index runs 0, 1, 2 ... with no gap | ok | 121 rows |
| calls do not overlap | ok | timestamp_ns read as the start of the call |
| timestamp_ns is the start of the call, as in the format | ok | start, judged from call overlaps |
| warm-up call labelled warmup, as in the format | FAIL | row 0 was labelled prefill, relabelled warmup (121 rows, llama.cpp counts 120 calls) |
| prefill call time matches llama.cpp prompt eval time | ok | 3310.6 ms against 3313.6 ms |
| dropped_events is 0 | ok | dropped_events: 0 |
| page timestamps never go down by more than 1 ms | ok | 76602 rows earlier than the row before, by at most 72 us |
| every page token_index exists in per_token | ok | 0 unknown |
| bytes_read matches the sum of add rows within 0.5%, per token | ok | 0 of 121 tokens exact, worst 0.16%, add rows hold 32.7 MiB more in all, 0.0 MiB of add rows fall between calls |

## 20261024_030743_OLMoE-1B-7B-0125-Q4_K_M.gguf_cap4200mib_file_r1

| Check | Result | Detail |
|---|---|---|
| per_token timestamps never go down | ok |  |
| token_index runs 0, 1, 2 ... with no gap | ok | 121 rows |
| calls do not overlap | ok | timestamp_ns read as the start of the call |
| timestamp_ns is the start of the call, as in the format | ok | start, judged from call overlaps |
| warm-up call labelled warmup, as in the format | FAIL | row 0 was labelled prefill, relabelled warmup (121 rows, llama.cpp counts 120 calls) |
| prefill call time matches llama.cpp prompt eval time | ok | 125.3 ms against 125.3 ms |
| dropped_events is 0 | ok | dropped_events: 0 |
| page events match bytes_read | n/a | no page_reads.csv.gz (run without --trace-pages) |

## 20261024_030835_OLMoE-1B-7B-0125-Q4_K_M.gguf_cap2508mib_file_r1

| Check | Result | Detail |
|---|---|---|
| per_token timestamps never go down | ok |  |
| token_index runs 0, 1, 2 ... with no gap | ok | 121 rows |
| calls do not overlap | ok | timestamp_ns read as the start of the call |
| timestamp_ns is the start of the call, as in the format | ok | start, judged from call overlaps |
| warm-up call labelled warmup, as in the format | FAIL | row 0 was labelled prefill, relabelled warmup (121 rows, llama.cpp counts 120 calls) |
| prefill call time matches llama.cpp prompt eval time | ok | 2618.3 ms against 2620.4 ms |
| dropped_events is 0 | ok | dropped_events: 0 |
| page events match bytes_read | n/a | no page_reads.csv.gz (run without --trace-pages) |

