# smoldot-jam

`smoldot-jam` embeds a GP 0.8.1 JAM light client in Python. It connects to
pinned WebTransport peers and follows authenticated headers continuously from
a caller-trusted genesis or checkpoint. It can verify state reads against an
authenticated root and expose UP0 announcements and CE128 block history for
display. Those observations are labeled `peer_announced`.

```sh
python -m pip install smoldot-jam
```

Release wheels target CPython 3.12–3.15 on Linux x86-64 (manylinux), macOS
arm64, and Windows x64. Source builds use Rust 1.99.1 and the Git dependency
pinned in `Cargo.toml` and `Cargo.lock`.

```python
from smoldot_jam import JamSmoldotClient

assert JamSmoldotClient.PROTOCOL_VERSION == "0.8.1"
```

Construct `JamSmoldotClient(response_callback)` and use
`add_chain(spec_json, genesis_hash, allow_provisional=False)` with the trusted
32-byte genesis hash. The default state policy requires a trusted anchor or
GRANDPA-finalized root. `allow_provisional=True` also permits state proofs
against posterior roots committed by an authenticated child header.

Send in-process JSON-RPC requests with `json_rpc_request(chain_id, request_json)`.
The callback receives JSON text on the native owner thread. Keep it short and
transfer results to your application through a bounded queue or event-loop
wakeup. `cancel_request(chain_id, id)` releases the caller's ownership and
forwards cancellation to the engine. A request ID stays reserved until its
terminal response arrives. Always call `close()` to join the native worker.

Use `submit_work_package(chain_id, request_id, core, package_bytes,
extrinsics_bytes, timeout_ms)` to submit via direct CE 133. Supply canonical GP
0.8.1 package bytes and concatenate the extrinsics in manifest order. The
binding accepts one outstanding submission per chain. Its callback carries a
`null` result for delivery acknowledgement, and terminal errors carry
`error.data.sent` to indicate whether delivery may have occurred. The same
`cancel_request` ownership applies to both request paths.

See the [native API and trust model](https://github.com/arjanz/smoldot/blob/b0c5b7ab5bc0f77dcfcc1d1b5306abf3f726ace4/docs/jamsdk-native.md).

## Build and release

From the repository root, use an active Python environment with maturin and
pytest installed.

```sh
cargo +1.99.1 test --locked
RUSTUP_TOOLCHAIN=1.99.1 maturin build --release --locked --compatibility pypi --out dist
python -m pip install --force-reinstall --no-deps --no-index --find-links dist smoldot-jam
python -m pytest -q
```

The JAM release workflow builds and tests wheels on branch pushes and manual
runs. Pushing a `v<version>` tag, such as `v0.1.1`, publishes to PyPI after
the wheel and source distribution checks pass. The tag must match the
package version in `Cargo.toml`. The publish job uses the `PYPI_API_TOKEN`
organization secret in the `pypi-jam` environment.
