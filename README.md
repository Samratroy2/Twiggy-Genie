# Twiggy Genie

Food ordering over MCP: a commerce API, a remote MCP server at `/mcp`, and the Genie web agent.
One Python process (FastAPI + official MCP SDK + SQLite).

## Run

```bash
pip install -r requirements.txt
export LLM_BASE_URL=... LLM_API_KEY=... LLM_MODEL=...   # only Genie needs these
python main.py                                          # http://localhost:8000
```

Restaurants follow their opening hours in IST. Set `APP_TIME=13:00` to demo at any hour.

## Deploy

Any Docker host works (Render, Railway, Fly). Set the `LLM_*` variables; the host's `PORT` is picked up.
Use one instance, and attach a disk and point `DB_PATH` at it to keep data.

## Get a test token

```bash
curl -X POST http://localhost:8000/api/eval/token -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

`diet`: veg, jain, eggetarian, nonveg. `allergens`: dairy, gluten, soy, peanut, tree_nut, egg,
shellfish (`nuts` blocks both peanut and tree_nut). Others are rejected, because the dataset
cannot show a dish is free of them.

## Connect an MCP client

URL `http://localhost:8000/mcp`, header `Authorization: Bearer <token>`.

- **MCP Inspector:** `npx @modelcontextprotocol/inspector`, transport Streamable HTTP.
- **Cursor** (`~/.cursor/mcp.json`):
  `{"mcpServers":{"twiggy":{"url":"http://localhost:8000/mcp","headers":{"Authorization":"Bearer TOKEN"}}}}`
- **Claude Desktop** (through the `mcp-remote` bridge):
  `{"mcpServers":{"twiggy":{"command":"npx","args":["mcp-remote","http://localhost:8000/mcp","--header","Authorization: Bearer TOKEN"]}}}`

Tools: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`,
`place_order`, `track_order`, `cancel_order`, `order_history`.

## Test and evaluate

```bash
python -m pytest -q
APP_TIME=13:00 python main.py            # one terminal
python evals/run_evals.py                # another; use --delay 5 on rate-limited free tiers
```

For cost, set `PRICE_IN_PER_M` and `PRICE_OUT_PER_M` (USD per million tokens).

## Eval results

Not yet run with a real model. Paste `evals/RESULTS.md` here after running.

Dataset limits that affect the sample intents: Pune, Delhi and Bengaluru have no paneer or
chicken biryani; Chennai, Hyderabad and Mumbai have no tree-nut-free dessert at ₹150 or less;
there is no "Spice House 7".

## Known limits

- An external MCP client's "yes" cannot be verified by the server (see ARCHITECTURE.md).
- SQLite on a host without a persistent disk loses accounts and orders on redeploy.
- `/api/eval/token` is open, as the test contract requires. No rate limiting.
- Genie streams tool events live; the reply text arrives in one piece.
