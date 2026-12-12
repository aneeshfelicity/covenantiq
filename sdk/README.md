# smbc-ai-sdk

Thin Python client for the CovenantIQ REST API (sync + async). `pip install -e sdk`

```python
from smbc_ai_sdk import CovenantIQClient, CovenantIQNotFound
c = CovenantIQClient("http://localhost:8000", persona="maya")
print(c.get_covenant_status("BRW-001")["status"])
try:
    c.get_covenant_status("BRW-003")   # not entitled -> same 404 as a missing id
except CovenantIQNotFound: ...
for event, data in c.stream_chat("Stress Helios EBITDA -10% and +100bps"):
    print(event, data)
```

## Flask
```python
from flask import Flask, jsonify
from smbc_ai_sdk import CovenantIQClient
app = Flask(__name__); cli = CovenantIQClient(persona="elena")
@app.get("/status/<bid>")
def status(bid): return jsonify(cli.get_covenant_status(bid))
```

## Django (view)
```python
from django.http import JsonResponse
from smbc_ai_sdk import CovenantIQClient
def status(request, bid):
    return JsonResponse(CovenantIQClient(persona="elena").get_covenant_status(bid))
```

## Notebook (async)
```python
from smbc_ai_sdk import AsyncCovenantIQClient
async with AsyncCovenantIQClient(persona="maya") as c:
    r = await c.chat("What is Helios net leverage?")
    print(r.final_answer)
```
