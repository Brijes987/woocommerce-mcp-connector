# What the agent can and cannot do

## Can

| Capability | Tool | Example |
|---|---|---|
| Look up an order's status, totals, items, shipping method | `get_order` | "Order 1001 is *processing*, Express shipping, 3 items" |
| Verify the customer before sharing | `get_order(order_id, email)` | Mismatch → `NOT_FOUND` (identical to a missing order) |
| Find a customer's orders | `search_orders(email=...)` | Exact, case-insensitive email; output stays masked |
| Find an order by number | `search_orders(order_number="1001")` | Matches order ID or the store's order number |
| Browse recent orders / by status / date | `list_orders` | "Completed orders since 25 Sep" |
| Share tracking, when the store has it | `get_order` | Only if a plugin wrote it to order meta under an allowlisted key |
| Browse the catalogue | `list_products`, `get_product` | Plain-text description, ≤ 500 chars |
| Answer "is it in stock?" | `check_inventory` | Status, quantity (if stock is managed), backorder setting, `as_of` |

## Cannot

- **Write anything.** No cancellations, refunds, order edits, stock changes. The HTTP layer refuses every non-GET method.
- Export customer data. Output is masked (name `Priya S.`, email `p***@domain`, phone `***1000`, address → city/postcode/country only); notes, IP, user agent, company, payment details and internal meta are never returned.
- Get real-time updates. No webhooks: it polls, and stock/product reads are cached (30 s / 60 s; see `as_of`).
- Search the whole order history. `search_orders` examines at most the 100 most recent matches of the store's search and says `truncated: true` when more may exist.
- Find variation SKUs, work across multiple stores, or tell you an API key's permission level.
- Invent tracking. WooCommerce has no native tracking field; if the store doesn't record it, there is none to show.

## Risks and how they are handled

| Risk | Mitigation | Residual risk |
|---|---|---|
| **Prompt injection** via merchant-controlled text (product names/descriptions, line items, tracking values) | HTML stripped, descriptions capped at 500 chars, tracking sub-fields allowlisted, server `instructions` tell the agent to treat output as data | Plain text can still contain instruction-like sentences (the fake store ships one). The agent platform must also treat tool output as untrusted |
| **Order enumeration**: anyone can guess "order 1043" | `get_order(email=...)` returns `NOT_FOUND` on mismatch, same as a missing order; optional `REQUIRE_EMAIL_FOR_ORDER_LOOKUP=true` enforces it | If the agent skips the email, `get_order` still works. Turn the setting on in production |
| **Stale stock** | 30 s / 60 s TTLs, `as_of` in the response | Customer may see a number that changed seconds ago; don't promise stock |
| **Store overload** | 5 req/s token bucket, ≤ 50 rows per page, ≤ 2 pages per search, one 30 s budget per call, retries capped | Limits are per process, not shared across instances |
| **Wrong "no results"** | `truncated` / `has_more` / `note` when pages weren't read | Agent must obey the flag |
| **Key has write permission** | GET-only client; docs say to create a Read key | The API can't confirm the key's permission level |
| **PII exposure** | Masked by default; allowlist rather than blocklist; PII-free audit logs; startup warning if `REVEAL_PII=true` | Masked values still reveal city, postcode and email domain |

## Long-term fix (what a managed connector should do instead)

Webhooks plus incremental sync into a store-side index (real-time status, full-history search, no
per-call scraping of the REST API); OAuth-style scoped authorisation with per-tenant secrets in a vault
and rotation; shared rate limiting and caching across instances; a shipment-tracking integration
rather than reading plugin meta; per-merchant policy for what the agent may reveal; metrics and alerting
on deflection, wrong-data escalations and upstream health.

## Decisions I made and why

- **API keys, not OAuth.** WooCommerce's REST API authenticates server-to-server with a consumer key/secret pair (HTTP Basic over HTTPS). Its OAuth 1.0a support is a request-signing scheme for plain HTTP, and `/wc-auth` is a consent flow that ends by handing out the same kind of key pair, so neither gives scoped, expiring tokens. A hand-created Read key is the simplest and safest option. Trade-off: keys don't expire and only have read / write / read-write scope; rotation is manual.
- **Read-only, enforced in code.** Telling merchants "we only read" is a promise; one `request()` that raises on
  any non-GET is a guarantee, and a test covers it. Writes (refunds, edits) would need explicit opt-in and
  confirmation flows, a separate project.
- **Masking is on by default and built into the normaliser.** The agent needs "Priya S., Bengaluru" to be
  helpful, not a full address. Because outputs are built from an allowlist, forgetting to mask in a new tool
  is not possible. Unmasking is an explicit, logged configuration choice.
- **Email check on `get_order` returns the same error as "not found".** Otherwise the tool leaks which order IDs exist.
- **Exact-match email search done client-side, within a 2-page cap, with a `truncated` flag.** WooCommerce's
  `search` is substring-based. The flag matters more than the cap: "no more orders" must never be said when pages went unread.
- **Breaker counts tool-level failures after retries, and 4xx count as healthy.** Retries inside one call shouldn't
  trip it; a 404 proves the store is answering.
- **One time budget per tool call.** Rate-limit waits, retry sleeps and requests all draw on the same 30 s, so an
  agent is never left hanging, and a long `Retry-After` fails fast instead of sleeping.
- **Logs on stderr only.** stdout is the MCP channel; one stray print would corrupt the session (there is a test).
- **`mcp<2` pinned.** The 2.x SDK renamed `FastMCP`; the pin keeps the code on the API the docs show.
