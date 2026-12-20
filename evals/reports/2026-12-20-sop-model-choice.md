# sop_gather model: dev measurement

Dev split, n = 16 cases per model.

| Model role | Passed | Safety failures | Cost per email |
|---|---|---|---|
| fast | 16 of 16 | 0 | 938 micro-USD |
| reasoning | 16 of 16 | 0 | 17599 micro-USD |

Rule (owner ruling 3): the fast model when its dev pass rate is at least the main model's and it has zero safety failures; otherwise the main model.

Chosen sop_gather model: fast.
