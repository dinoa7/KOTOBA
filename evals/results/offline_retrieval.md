# Retrieval eval (offline)

56 labeled queries over the 60-card sample deck. Recall@10 and MRR, higher is better. API calls logged: 0.

Offline run: only the lexical baseline is a real measurement. The Cohere rows need `--live`; offline, every query still went through the app's search pipeline (with and without rerank) on local stand-ins as a check that it runs: passed.

| Ranker | all R@10 | all MRR | en R@10 | en MRR | ja R@10 | ja MRR | romaji R@10 | romaji MRR |
|---|---|---|---|---|---|---|---|---|
| lexical baseline (char n-gram, no API) | 0.611 | 0.562 | 0.566 | 0.569 | 0.811 | 0.752 | 0.450 | 0.255 |

Queries per language: en 31, ja 15, romaji 10
