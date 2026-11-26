# Optional capability hints

`skills/<capability>.md` is free text appended to that capability's generated tool description.
Optional, and normally absent: the request shape comes from the schema pack (`schema-packs/`), so it
can't go stale when a schema changes. Only add a hint for something the pack can't express.
