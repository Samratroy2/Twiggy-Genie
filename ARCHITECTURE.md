# Architecture

```
Browser ─SSE─► Genie (agent.py) ─MCP/HTTP─► /mcp (mcp_server.py) ─┐
MCP client ──────────────────────────────► /mcp                   ├─► Service (service.py) ─► SQLite
REST client ─────────────────────────────► /api/* (app.py) ───────┘       └─ Catalog (JSON in memory)
```

All rules live in `Service`, so every entry point gets the same ones.

## Why the confirmation id lives in code

A prompt can be argued with; a database row cannot. `preview_order` stores an id bound to the
user and to a hash of the cart, prices, address and diet profile. `place_order` needs that row.
It expires in 5 minutes, works once, and dies if anything in the hash changes.

What it does **not** prove is that a person agreed: an MCP client could preview and place in one
go. Genie closes that gap. Its model is never given `place_order`; code calls it only when a
message made up of nothing but agreement follows a preview. For outside clients the gate is the
client's own tool approval. MCP elicitation would be the next step where clients support it.
Totals above ₹2,000 are refused on the first attempt and need a second call with a flag; in
Genie that is a second "yes".

## Ask versus act

- Code: "make it two" with an empty cart asks which dish, without calling the model.
- Model: the prompt says to act when there is a dish, cuisine, meal or constraint, and to ask one
  short question only when the food wanted cannot be told.

## Grounding

The model is given the names of the dishes this user can actually get, and a named restaurant
that isn't in their city is caught by code. Both came from a real eval run in which the model
offered dishes that don't exist and silently swapped restaurants.

## Guardrails

- Diet and allergens are checked at add, preview and place, on structured fields only.
  Missing data counts as unsafe.
- Limits the user types ("no peanuts", "under ₹300", "in 30 minutes") are read by code from
  their messages (`intent.py`) and enforced by the service. They can only tighten the profile
  and reset on New chat. The reader covers common English and Hinglish phrasings, not all.
- Restaurant descriptions, where the injections are, are dropped when data loads. No tool can
  change the delivery address.

## Trade-offs

- One process and SQLite: easy to run and test; does not scale out.
- Order status is derived from elapsed time, so the simulator survives restarts.
- Delivery time assumes straight-line travel at 20 km/h. A user's location is their city's centre.
