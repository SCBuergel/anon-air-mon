# Air recorder: instructions for AI sessions

**This repository is public.** No secrets, no addresses or device numbers of the home, no recorded data, no paths of the owner's machines.

A push to `main` goes live on the home server within about five minutes. Push only what the user asked to push, after review.

- Python standard library only. The home server installs no packages for an app.
- The app reaches the air monitor and nothing else: no internet, no name lookup. Addresses and limits are in the home server's repository, `apps/air.conf`, and cannot be changed from here.
- Every answer of the monitor stays whole in `reading`. `hourly` is derived from it and can be rebuilt with `air.numbers`.
- A change to the tables is a new file in `migrations/`, `NNNN-name.py` or `.sh`. It runs once, before the new version starts, without network, with `DATA` set. Never change one that was pushed. The version before must still be able to read the result.
- `/api/fields` must answer 200 within a minute after a start, and `/api/latest` must keep `ts`: the home server watches both.
- A field can be missing in an answer. The monitor may get other firmware that leaves some out.
- Before a push: `python3 -m unittest`, and for anything about starting, data or migrations also the container test in the home server's repository, which takes the code from this folder.
