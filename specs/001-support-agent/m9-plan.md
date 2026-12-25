# M9: a public demo server (plan, 2026-12-24)

**Waiting for the owner's approval. Nothing of this is built.** Scope of 2026-12-23: fake ERP, recorded answers, no backups, separate
production secrets.

## What a visitor gets
A public address with the console of `make demo-ui`. The page says that the company is fictional and the answers are recorded. The visitor signs
in with one click as *Sam (supervisor)* or *Fei (finance)*, sees the four demo mails, looks at the evidence, approves the claim and
releases the reply. They cannot write as a buyer. The server has no Anthropic key and sends no real mail.

## What is built, after approval
1. **`infra/compose.prod.yml`:** Postgres, Valkey, object store, Mailpit, the two search models, API, worker, tool server, shipping mock,
   console, Caddy. Only Caddy has public ports (80 and 443, automatic certificate). No Odoo, no Langfuse, no Mailpit page in public.
2. **Sign-in for visitors:** two buttons that give a short session of a demo account. Today's access tokens are not meant for the public. It is
   sign-in, so it gets the full process.
3. **Reset every hour** from the demo template, then the four mails again. It removes what visitors wrote; the page shows the time of the
   next reset. Two visitors in the same hour share one state.
4. **Limits:** requests per address, length of own replies, log size (10 MB, three files per container).
5. **Secrets:** a script makes new ones on the server, in a file that only root can read. None comes from the development machine, none goes to
   GitHub, no command prints them.
6. **Deploy script:** images from GitHub's registry by digest, started over SSH from your computer, health check, and the previous version again if
   it fails. No deploy key in GitHub. The demo data is built on the server, because the data sets may not be redistributed.
7. **Check on the server:** memory under load and the time of one knowledge search (M9.6). Then the GIF and the address in the README.

**Order:** 1, 5 and 6 with a private address; measure (7); then 2 to 4; then public. One PR, one gate review.
**Done when** a stranger can go through the claim in a browser within five minutes, the reset works, and a port scan shows only 80, 443 and SSH.

## Main risks
- **Memory.** Without Odoo the containers use about 4.1 GB when idle here; the two search models are 3 GB of it and may need more under load.
  Not measured on a server. If 8 GB is too little: 16 GB, or stored search scores for the four mails instead of the search models.
- **Missing recordings.** *Reject*, *Change the amount* and *Draft with AI* have no recorded answer for every path. The page must say so, or
  those buttons are switched off in public. I recommend switching them off, except where a recording exists.
- **Text of visitors** is visible to others until the next reset.

## What only you can decide

| Question | My recommendation |
|---|---|
| **1. Server** | netcup VPS 1000 G12.5, x86, 4 vCPU, 8 GB, 256 GB, in the EU, with monthly term |
| **2. Domain** | A `.com` at Porkbun, in your name; or a subdomain of one you already have (no cost) |
| **3. Monthly cost** | A limit of EUR 22 for the 8 GB server (or CX43) and the domain; EUR 35 if it must be 16 GB |
| **4. Visitors sign in with one click?** | Yes. The other way is to give a token only to people you invite: less to build, but few will try it |
| **5. How long does it stay up?** | Six months, then decide again |
| **6. Licence of the code** | The repository is public but has no licence, so nobody may reuse it. MIT if you want to allow that |

You also have to open the accounts, pay, and put your SSH key on the server. I never need those passwords.

**Prices, read on the providers' pages on 2026-12-24:**

| Server | 8 GB | 16 GB | Notes |
|---|---|---|---|
| [netcup VPS G12.5](https://www.netcup.com/en/server/vps) | EUR 16.68 | EUR 30.96 | monthly term, with 19 % VAT and IPv4; 12 months: 14.50 / 26.92 |
| [Hetzner CX33 / CX43](https://www.hetzner.com/cloud/cost-optimized/) | EUR 8.99 | EUR 16.49 | without VAT, IPv4 0.50 more; **shown as not available** |
| [Hetzner CPX32 / CPX42](https://www.hetzner.com/cloud/regular-performance/) | from EUR 30.49 | from EUR 59.49 | without VAT, EU |
| [DigitalOcean Basic](https://www.digitalocean.com/pricing/droplets) | USD 48 | USD 96 | before tax |

If Hetzner's CX43 (16 GB) can be ordered on the day you decide, take it: about EUR 20 with 19 % VAT and IPv4, and the memory risk is gone.
[Domain at Porkbun](https://porkbun.com/products/domains): `.com` USD 11.81 a year; `.dev` USD 8.75, then 12.87. The certificate
([Caddy](https://caddyserver.com/docs/automatic-https)) and the
[registry for public images](https://docs.github.com/en/billing/concepts/product-billing/github-packages) are free.
