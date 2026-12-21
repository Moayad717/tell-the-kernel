# tinyllama-1.1b-chat-v1.0 at 450mib: what sets the eviction age group

Run: 20261101_053249_tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf_cap450mib_file_pin45mib_r1

Steady decode tokens 10 on, 16,012,135 evicted 4 KiB pages. Young means evicted less than 301 MiB of the order of use after last use. Overall young share 0.612.

## By faulted

| faulted   |   evicted_share |   young_share |   mean_age_mib |
|:----------|----------------:|--------------:|---------------:|
| False     |           0.919 |         0.612 |        357.315 |
| True      |           0.081 |         0.611 |        357.808 |

## By window_faulted

| window_faulted   |   evicted_share |   young_share |   mean_age_mib |
|:-----------------|----------------:|--------------:|---------------:|
| False            |           0.281 |         0.595 |        361.583 |
| True             |           0.719 |         0.619 |        355.706 |

## By read_as

| read_as     |   evicted_share |   young_share |   mean_age_mib |
|:------------|----------------:|--------------:|---------------:|
| 4 KiB       |           0.902 |         0.648 |        348.539 |
| large folio |           0.098 |         0.283 |        438.065 |
| unknown     |           0     |         0     |        397.471 |

## By last_eviction

| last_eviction   |   evicted_share |   young_share |   mean_age_mib |
|:----------------|----------------:|--------------:|---------------:|
| none            |           0.011 |         0.605 |        363.771 |
| old             |           0.332 |         0.482 |        389.803 |
| young           |           0.657 |         0.678 |        340.856 |

## By read_as and faulted

|                        |   evicted_share |   young_share |   mean_age_mib |
|:-----------------------|----------------:|--------------:|---------------:|
| ('4 KiB', False)       |           0.827 |         0.649 |        348.283 |
| ('4 KiB', True)        |           0.074 |         0.637 |        351.384 |
| ('large folio', False) |           0.092 |         0.282 |        438.384 |
| ('large folio', True)  |           0.006 |         0.307 |        433.415 |
| ('unknown', False)     |           0     |         0     |        397.471 |
