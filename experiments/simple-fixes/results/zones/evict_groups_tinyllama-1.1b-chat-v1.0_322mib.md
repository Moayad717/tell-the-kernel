# tinyllama-1.1b-chat-v1.0 at 322mib: what sets the eviction age group

Run: 20261025_014500_tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf_cap322mib_file_r2

Steady decode tokens 10 on, 16,913,260 evicted 4 KiB pages. Young means evicted less than 301 MiB of the order of use after last use. Overall young share 0.588.

## By faulted

| faulted   |   evicted_share |   young_share |   mean_age_mib |
|:----------|----------------:|--------------:|---------------:|
| False     |           0.923 |         0.588 |        280.646 |
| True      |           0.077 |         0.592 |        280.095 |

## By window_faulted

| window_faulted   |   evicted_share |   young_share |   mean_age_mib |
|:-----------------|----------------:|--------------:|---------------:|
| False            |           0.283 |         0.562 |        284.959 |
| True             |           0.717 |         0.599 |        278.887 |

## By read_as

| read_as     |   evicted_share |   young_share |   mean_age_mib |
|:------------|----------------:|--------------:|---------------:|
| 4 KiB       |           0.875 |         0.641 |        269.336 |
| large folio |           0.125 |         0.221 |        359.281 |

## By last_eviction

| last_eviction   |   evicted_share |   young_share |   mean_age_mib |
|:----------------|----------------:|--------------:|---------------:|
| none            |           0.01  |         0.572 |        285.312 |
| old             |           0.366 |         0.482 |        301.649 |
| young           |           0.623 |         0.651 |        268.157 |

## By read_as and faulted

|                        |   evicted_share |   young_share |   mean_age_mib |
|:-----------------------|----------------:|--------------:|---------------:|
| ('4 KiB', False)       |           0.805 |         0.642 |        269.113 |
| ('4 KiB', True)        |           0.07  |         0.63  |        271.91  |
| ('large folio', False) |           0.118 |         0.219 |        359.593 |
| ('large folio', True)  |           0.008 |         0.249 |        354.487 |
