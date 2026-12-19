# TraceLens log format

TraceLens compares two logs of the same test: one from the RTL simulation and one from the SystemC/TLM functional model. Both use the same plain-text, line-based format. The parser lives in `backend/app/parser/log_parser.py` and the event model in `backend/app/models/events.py`.

## Line format

```
<timestamp_ns> | <txn_id> | <event_type> | <field=value> [field=value ...]
```

- Exactly four fields separated by `|`. Whitespace around each field is ignored.
- Blank lines and lines starting with `#` are skipped.
- Any other line that doesn't match raises `LogParseError` with its line number, and `POST /analyze` returns HTTP 422.

Each parsed event also records its 1-based `line_no` in the source log, so findings and tool results can cite exact lines.

| Field | Type | Notes |
|---|---|---|
| `timestamp_ns` | integer, >= 0 | Simulated time in nanoseconds |
| `txn_id` | string | Transaction identifier. The aligner matches RTL to TLM by this first |
| `event_type` | enum | One of the event types below |
| `field=value` | space-separated pairs | Keys: `addr`, `data`, `mode`, `state`, `note`. Values contain no spaces |

`addr` and `data` are hex strings and are lower-cased on parse, so `0xAB` and `0xab` compare equal.

## Event types

| Event type | Typical fields | Meaning |
|---|---|---|
| `REG_WRITE` | `addr`, `data` | Register write |
| `REG_READ` | `addr`, `data` | Register read and the value returned |
| `BUS_ACCESS` | `addr`, `mode` (`READ`/`WRITE`), `data` | Bus transaction |
| `PKT_TX` | `data`, `state` | Packet transmitted, with protocol state |
| `PKT_RX` | `data`, `state` | Packet received, with protocol state |
| `ANNOTATION` | `note` | Testbench note such as `CRC_ERROR`, `HEADER_ERROR`, `FILTER_START`. Not aligned, kept as context |

Protocol `state` is one of `IDLE`, `FILTER_ACTIVE`, `FILTER_DONE`, `ERROR`.

## Example

```
# RTL log
1005 | TXN0001 | REG_WRITE  | addr=0x97B7 data=0x8B529B4A
1018 | TXN0003 | BUS_ACCESS | addr=0xA02F mode=READ data=0x94B2B8FD
1021 | TXN0004 | PKT_TX     | data=0x9B08923D state=IDLE
1024 | TXN0000 | ANNOTATION | note=CRC_ERROR
```

## How the two logs are compared

1. **Align** (`app/alignment/aligner.py`): pair RTL and TLM events by `txn_id`; events left over are paired by `(event_type, addr)` in order. Annotations are set aside.
2. **Detect** (`app/detection/detector.py`): classify each divergence into one of 7 categories.
3. **Localize** (`app/localization/localizer.py`): order findings by RTL timestamp; the earliest is the first divergence.

## Mismatch categories

| Category | Raised when |
|---|---|
| `ADDRESS_MISMATCH` | An aligned pair has different `addr` |
| `DATA_MISMATCH` | Same `addr`, different `data` |
| `STATE_MISMATCH` | Different protocol `state` |
| `TIMING_MISMATCH` | Timestamps differ by more than the threshold (default 100 ns, set per request with `timing_threshold_ns`) |
| `MISSING_TRANSACTION` | Event in RTL with no TLM counterpart |
| `EXTRA_TRANSACTION` | Event in TLM with no RTL counterpart |
| `ORDERING_MISMATCH` | Aligned events appear in a different relative order in TLM than in RTL. A swap is not reported when the TLM timestamps themselves are reversed by no more than the timing threshold (normal for a loosely timed model) |
