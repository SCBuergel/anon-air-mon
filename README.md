# Air recorder

Asks an AirGradient air monitor for its values every minute, keeps every answer whole, and shows them as charts. Python standard library only.

It runs on the home server, which deploys the branch `main` by itself: **a push is live within about five minutes.** If the new version does not start or a migration fails, the home server goes back to the version before, with its data.

## Trying it

```
mkdir -p /tmp/air && DATA=/tmp/air python3 migrations/0001-tables.py
DATA=/tmp/air PORT=8701 MONITOR_URL=http://ADDRESS/measures/current python3 air.py run     # then http://127.0.0.1:8701/
python3 -m unittest
```

No login of its own: it answers on 127.0.0.1 only, and a web server in front of it decides who gets in.

## Settings

All from the environment; on the home server they are set in its `apps/air.conf`.

| Name | Meaning |
| --- | --- |
| `DATA` | Folder of the database `air.db` |
| `PORT` | Where it answers, on 127.0.0.1 only |
| `MONITOR_URL` | The monitor's page with the current values as JSON |
| `INTERVAL_SECONDS`, `TIMEOUT_SECONDS` | Time between readings, and how long to wait for an answer |
| `BACKUP_TO`, `BACKUPS_KEPT` | For `air.py backup`: the folder, and how many daily copies stay |

## Pages

`/` charts, `/api/latest`, `/api/fields`, `/api/series?field=&from=&to=`, `/api/readings.csv?from=&to=` (times in Unix seconds, CSV at most 32 days).

## Licence

MIT, see [LICENSE](LICENSE).
