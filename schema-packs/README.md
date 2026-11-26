# Schema packs (vendored)

Copied as-is from `decision-support-system/var/schema-packs/` (which DSS fetches from
OpenAgriNet/network-specs, tag `schema-packs-v0.1`). Read-only data; nothing here is fetched at runtime.

The agent reads, per pack (`src/dss_single_agent/schema_pack.py`):
- `attributes.yaml`  → `@type`, context URI, field types / formats / allowed values
- `profile.json`     → `filterable_paths` (fields a request may set), `indexable_paths` (needs a location?)
- `examples/*.json`  → an example value per settable field

`AgricultureResource` is the shared base the other packs `$ref`.
