# M9: a public demo server

**Approved by the owner on 2026-12-25 with changes; built in PR #13, runs on 127.0.0.1.** The first version of this plan
(8 GB, search models on the server) is in the history at fb1f934.

## What was decided
- 4 GB server. No search models: the searches of the four recorded mails are stored. Memory limits of 3 GB at most.
- The demo database is built here and copied over SSH.
- One-click sign-in as Sam or Fei, short sessions, only in the public demo.
- What has no recorded answer is off on the page and refused by the server.
- The stack refuses to start with an Anthropic key.
- At most EUR 12 a month, monthly term, three months. The owner buys server and domain after seeing it here.
- `release.yml` publishes nothing before the merge. The code has the MIT licence.

## Memory
The limits add up to 2,784 MB. Peaks measured here on 2026-12-24 (`memory.peak`, file cache included), after a fresh start, one more
reset and two walks through the whole claim in a browser:

| Worker | API | Postgres | Tool server | Console | Shipping mock | Reset | Object store | Caddy | Mailpit | Valkey | **Sum** |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 441 | 207 | 142 | 119 | 90 | 89 | 80 | 70 | 21 | 21 | 9 | **1,289 MB** |

An earlier run with 320 requests at once had 244 MB for the API and 1,320 MB in all. The peaks were not at the same moment, so the sum is an upper bound for that run. Not measured: hours of use, and a real server.

## What only the owner can do
| | |
|---|---|
| **Server**, 4 GB, x86-64, EU, monthly | see below |
| **Domain** | [Porkbun](https://porkbun.com/products/domains) `.com` USD 11.81 a year; a subdomain you already have costs nothing |
| **Then** | SSH key on the server, DNS A record, run the workflow `release`, set the five packages to public |

Prices read on 2026-12-24, with 19 % German VAT and IPv4, monthly term:

| Server | A month | Notes |
|---|---|---|
| [OVH VPS-1](https://www.ovhcloud.com/de/vps/), 2 vCPU, 4 GB, 40 GB | EUR 5.34 | no set-up fee; stock not checked |
| [netcup VPS 500 G12.5](https://www.netcup.com/en/server/vps), 2 vCPU, 4 GB, 64 GB | EUR 9.50 to 10.93, by location | set-up fee for the monthly term not checked |
| [IONOS VPS M+](https://www.ionos.de/server/vps), 2 vCPU, 4 GB, 120 GB | EUR 12.00 | plus EUR 10 once |
| [Hetzner CX23](https://www.hetzner.com/cloud/cost-optimized) | EUR 7.13 | shown as not available |

**Recommendation:** OVH VPS-1. With a `.com` domain the total is about EUR 6 to 7 a month.
