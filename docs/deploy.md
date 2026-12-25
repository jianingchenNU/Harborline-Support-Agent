# The public demo

Anybody can open it, sign in with one click as Sam or Fei, and finish the damage claim. The answers are
recorded, the ERP is a fake one, no real mail is sent, and every hour everything starts again.

## On this computer

| Command | What it does |
|---|---|
| `make demo-public` | Makes the data, starts the public stack on <http://localhost:8088> |
| `make demo-public-reset` | Starts the demo again now instead of at the next hour |
| `make demo-public-down` | Ends it. The volumes stay |

It is the production file (`infra/compose.prod.yml`) with its own containers, volumes and secrets, beside the
development stack. To make its data it stops the API and the worker of the development stack; `make up` brings
them back. Use `localhost`, not `127.0.0.1`. It refuses to start while `ANTHROPIC_API_KEY` is set in the shell.

If you delete `data/public`, new passwords are made and the old database volume does not accept them.

## What is different from the local demo

- **Sign-in:** one click, only Sam and Fei, a session of 30 minutes at most. No access token works.
- **Switched off, on the page and on the server:** *Reject*, *Change the amount*, *Draft with AI*, writing as a buyer.
  They have no recorded answer.
- **Search:** the two search models do not run. The searches of the four mails are stored; any other search
  counts as "search unavailable", and the ticket goes to a person.
- **Limits:** from one address 300 requests a minute, of them 30 changes and 10 sign-ins; a text of up to 4 KB. Page files are not counted.
- **Other visitors** see what you write until the next reset. If a reset fails, the demo closes.

## On a server

Needs: x86-64, 4 GB of memory, Docker with Compose, `rsync`, a user in the group `docker`, and a DNS A record
of the domain (no AAAA record: with IPv6 all visitors would share one address behind Docker's proxy). Open ports: 22, 80, 443.

1. On the server, once: create `/opt/harborline`, owned by that user.
2. On GitHub, after the merge: run the workflow `release` on `main`. It publishes five images with the commit as
   tag. New packages are private at first: set the five to public once, or the server cannot fetch them.
3. Here, on the same commit of `main` and without changes: `make demo-public-bundle`, then `scripts/deploy_public.sh <user@server> <domain>`.

The script copies the compose file, a few scripts and the demo database (about 1 MB) over SSH. The server makes its own secrets at
the first start; none is copied or shown. If a new release does not get healthy, the one before it is started again.
To go back by hand: `bash /opt/harborline/releases/<old>/start.sh /opt/harborline <old>` on the server.

**Not tested yet:** the script against a real server, the images from the registry and the certificate. Tested here: `start.sh`
with a good release, and with a broken one followed by the return to the good one.
