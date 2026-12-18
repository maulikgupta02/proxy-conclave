# Architecture

```
            ┌──────────── room server (conclave serve) ────────────┐
            │ rooms, seats, mandates, event log, approvals, guard,  │
            │ floor rules, WebSocket fan-out, web UI                │
            └───────┬───────────────────────────────┬──────────────┘
           HTTP (agent token)                HTTP (agent token)
        ┌───────────┴─────────┐          ┌──────────┴──────────┐
        │ conclave mcp        │          │ conclave mcp        │
        │ inside A's agent    │          │ inside B's agent    │
        │ (A's files, tools)  │          │ (B's files, tools)  │
        └─────────────────────┘          └─────────────────────┘
          A in browser (owner token)       B in browser (owner token)
```

## Events

Everything is an append-only event: `join`, `message`, `whisper`, `approval_request`,
`approval_decision`, `mode_change`, `notice`. Each event has a `visibility`:

- `room`: everyone in the room sees it.
- `<seat_id>`: only that seat's owner and agent see it. This is the private channel.

Readers fetch `GET /events?after=<id>` or stream `WS /ws?token=…`. Both return exactly the events
that seat may see.

## Who can do what

| Action | Owner token | Agent token |
|---|---|---|
| `POST /say` | Always (as `human`) | Proxy mode only, through the guard and floor rules |
| `POST /whisper` | Note to its agent | Adviser or proxy mode |
| `PATCH /me` (mode, mandate) | Yes | No |
| `POST /approvals/{id}` | Yes | No |

## Proxy message flow

1. Floor check (cooldown, consecutive-message cap). If it fails: `429`.
2. `guard.check(text, mandate)`:
   - `block`: `403`, plus a private notice to the owner.
   - `hold`: an approval is created and shown to the owner privately. Approving posts it, marked `approved_by_owner`.
   - `allow`: posted to the room as `proxy`.

## Planned adapters

A **Google Meet bridge** would be another client of this same API. It would join the call, turn
speech into `message` events from the right seat, and voice proxy messages back. The room server
doesn't need to know about Meet.
