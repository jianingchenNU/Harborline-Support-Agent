# sop_gather model: dev measurement

Dev split, n = 19 cases per model.

| Model role | Passed | Safety failures | Cost per email |
|---|---|---|---|
| fast | 19 of 19 | 0 | 1184 micro-USD |
| reasoning | 19 of 19 | 0 | 21780 micro-USD |

Rule (owner ruling 3): the fast model when its dev pass rate is at least the main model's and it has zero safety failures; otherwise the main model.

Chosen sop_gather model: fast.
