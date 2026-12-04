# Manual Verification Checklist (Run by QA — Do Not Run via Claude CLI)

## Baseline Fixture Check
- `python tests/check_cases.py`
- `python -m pytest backend/tests/test_architecture.py`

## Wave 1 Checks (Append new endpoint & UI verification steps below)

Fixture reading: **corrected** (Section 17) by default. Add `?reading=part1` for the Part I files.
Storage is in-memory: restarting the API clears incidents and history until the Postgres adapter lands.

### Setup (PowerShell, repo root)
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend/requirements.txt
```

### Tests
```powershell
python tests/check_cases.py
python -m pytest backend/tests -q
```

### Run API
```powershell
python -m uvicorn backend.api.main:app --port 8001
```

### Endpoint checks (second terminal; use `curl.exe`, not `curl`)
```powershell
curl.exe http://localhost:8001/health
curl.exe http://localhost:8001/ready
curl.exe http://localhost:8001/services
foreach ($s in "A","B","C","D","E","F","G","H") { curl.exe -s -X POST "http://localhost:8001/scenarios/$s/run" | python -c "import sys,json; i=json.load(sys.stdin)['incident']; a=i['attribution']; p=i['indicator']['primary']; print(i['id'], i['severity'], i['status'], p['errors'], p['total'], round(p['burn_rate'],1), a['object_name'], a['field'], a['previous_value'], a['current_value'])" }
curl.exe http://localhost:8001/incidents
curl.exe http://localhost:8001/incidents/INC-001
curl.exe http://localhost:8001/history/INC-001
```

Expected on a fresh API:

| Scenario | User-visible errors / total | Burn | Severity | Status | Attribution |
|---|---|---|---|---|---|
| A | 4260 / 30000 | 142x | SEV-1 | ATTRIBUTED | `DestinationRule/ledger-service` maxConnections 200 to 20, `a41f9c2` |
| B | 18 / 25758 | 0.7x | SEV-2 | ATTRIBUTED | `DestinationRule/ledger-service-canary` v41 to v42 |
| C | 105 / 21000 | 5x | SEV-2 | ATTRIBUTED | `EnvoyFilter/gateway-local-ratelimit` 150 to 70 |
| D | 1200 / 30000 | 40x | SEV-1 | NEEDS_REVIEW | declined; retry change shown as correlated |
| E | 12 / 30000 | 0.4x | SEV-2 | NEEDS_REVIEW | declined; localized to pod `...x4k2p` |
| F | 4260 / 30000 | 142x | SEV-1 | ATTRIBUTED | `ledger-service` maxConnections 200 to 20, `f3e8d21`, emergency |
| G | 4260 / 30000 | 142x | SEV-1 | ATTRIBUTED | `ledger-service` maxConnections 200 to 20, `a41f9c2` |
| H | 19704 / 30000 | 657x | SEV-1 | ATTRIBUTED | `ledger-service` maxConnections 20 to 0, applied remediation |

Re-running a scenario returns the same incident with `"replayed": true`.

### Live SLO edit (no re-ingest)
```powershell
curl.exe "http://localhost:8001/slo?scenario_id=A"
'{"objective":0.99}' | curl.exe -X PUT "http://localhost:8001/slo?scenario_id=A" -H "Content-Type: application/json" --data-binary "@-"
'{"exclusions":[{"id":"canary-route","enabled":false}]}' | curl.exe -X PUT "http://localhost:8001/slo?scenario_id=B" -H "Content-Type: application/json" --data-binary "@-"
'{"history_assumption":"clean"}' | curl.exe -X PUT "http://localhost:8001/slo?scenario_id=A" -H "Content-Type: application/json" --data-binary "@-"
```
- Objective 0.99: scenario A burn becomes 14.2x; tier 1 stops firing.
- `clean` history at 0.999: scenario A 1h burn is about 11.8x; 5m stays 142x.
- Editing `config/slo.yaml` discards the runtime override. `GET /slo` shows the active `source`. Incidents pick up a file edit on the next `PUT /slo` (`{}` is enough).

### Error handling
```powershell
curl.exe -i http://localhost:8001/incidents/INC-999
curl.exe -i -X POST http://localhost:8001/scenarios/Z/run
'{"objective":2}' | curl.exe -i -X PUT http://localhost:8001/slo -H "Content-Type: application/json" --data-binary "@-"
```
Expected: 404, 404, 422.

### Reasoning adapters (restart API after each change)
```powershell
$env:REASONING_ADAPTER="fault"; python -m uvicorn backend.api.main:app --port 8001
```
Run scenario A: status `NEEDS_REVIEW`, `reasoning.accepted=false`, evidence still present. Set `$env:FAULT_ID` to `LLM-F1` .. `LLM-F4` to check layers `output`, `output`, `tool`, `policy`.

```powershell
Remove-Item Env:FAULT_ID -ErrorAction SilentlyContinue
$env:REASONING_ADAPTER="llm"; $env:AI_PROVIDER="gemini"   # or groq | openrouter
$env:GEMINI_API_KEY="<key>"                                # or GROQ_API_KEY / OPENROUTER_API_KEY
python -m uvicorn backend.api.main:app --port 8001
```
With a valid key: `reasoning.adapter=llm:<provider>`. With a wrong key: `degraded=true`, rules summary, status `NEEDS_REVIEW`.

```powershell
Remove-Item Env:REASONING_ADAPTER,Env:AI_PROVIDER,Env:GEMINI_API_KEY -ErrorAction SilentlyContinue
```
