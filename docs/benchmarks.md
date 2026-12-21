# Load benchmarks

Each cell is one 45 s Locust run on a laptop: one Uvicorn process, PostgreSQL, Redis and the load
generator all on the same machine. `2` wallets is the worst case (every transfer takes the same two row
locks). With 100 and 1,000 wallets, traffic is Pareto-skewed (alpha 1.16), so a few wallets stay hot.
Each run is timed from the moment all users have spawned, after the wallets are created.
Latencies include failed requests. Regenerate with `python loadtest/matrix.py`.

| Wallets | Users | Requests | Successful/s | p50 ms | p95 ms | p99 ms | 503 rate | Other failures |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 50 | 2194 | 48.8 | 1000 | 1800 | 2800 | 0.0% | 0 |
| 2 | 200 | 1902 | 42.3 | 3500 | 10000 | 15000 | 0.0% | 0 |
| 2 | 500 | 1652 | 35.7 | 7700 | 28000 | 34000 | 3.0% | 0 |
| 2 | 1000 | 1622 | 28.3 | 17000 | 39000 | 40000 | 22.4% | 0 |
| 100 | 50 | 1977 | 44.8 | 780 | 3200 | 4100 | 0.0% | 0 |
| 100 | 200 | 1922 | 42.6 | 3800 | 8700 | 12000 | 0.0% | 0 |
| 100 | 500 | 1964 | 44.1 | 8600 | 20000 | 29000 | 0.3% | 0 |
| 100 | 1000 | 1794 | 40.2 | 18000 | 28000 | 35000 | 0.0% | 0 |
| 1000 | 50 | 2134 | 47.5 | 670 | 2500 | 3500 | 0.0% | 0 |
| 1000 | 200 | 2013 | 45.2 | 4200 | 5500 | 6900 | 0.0% | 0 |
| 1000 | 500 | 2059 | 45.8 | 9200 | 14000 | 17000 | 0.0% | 0 |
| 1000 | 1000 | 1780 | 40.2 | 19000 | 31000 | 35000 | 0.0% | 0 |

Ledger reconciliation after all runs (ok, wallets with drift, unbalanced transactions): `True 0 0`
