# tinyllama-1.1b-chat-v1.0 at 450mib: what sets the eviction age group

Run: 20261101_053522_tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf_cap450mib_file_r1

Steady decode tokens 10 on, 12,593,648 evicted 4 KiB pages. Young means evicted less than 301 MiB of the order of use after last use. Overall young share 0.167.

## By faulted

| faulted   |   evicted_share |   young_share |   mean_age_mib |
|:----------|----------------:|--------------:|---------------:|
| False     |           0.913 |         0.168 |        335.776 |
| True      |           0.087 |         0.163 |        335.676 |

## By window_faulted

| window_faulted   |   evicted_share |   young_share |   mean_age_mib |
|:-----------------|----------------:|--------------:|---------------:|
| False            |           0.269 |         0.173 |        335.234 |
| True             |           0.731 |         0.166 |        335.963 |

## By read_as

| read_as     |   evicted_share |   young_share |   mean_age_mib |
|:------------|----------------:|--------------:|---------------:|
| 4 KiB       |            0.93 |         0.171 |        332.887 |
| large folio |            0.07 |         0.117 |        374.206 |
| unknown     |            0    |         0     |        386.783 |

## By last_eviction

| last_eviction   |   evicted_share |   young_share |   mean_age_mib |
|:----------------|----------------:|--------------:|---------------:|
| none            |           0.013 |         0.238 |        350.092 |
| old             |           0.816 |         0.175 |        335.464 |
| young           |           0.171 |         0.124 |        336.098 |

## By read_as and faulted

|                        |   evicted_share |   young_share |   mean_age_mib |
|:-----------------------|----------------:|--------------:|---------------:|
| ('4 KiB', False)       |           0.848 |         0.172 |        332.824 |
| ('4 KiB', True)        |           0.082 |         0.166 |        333.526 |
| ('large folio', False) |           0.065 |         0.117 |        374.36  |
| ('large folio', True)  |           0.005 |         0.115 |        372.157 |
| ('unknown', False)     |           0     |         0     |        386.783 |
