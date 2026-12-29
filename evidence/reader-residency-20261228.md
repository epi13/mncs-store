# Embedded Store reader on Fedora

Two fresh processes used the installed Environment f20c5337dcfd consumer
against generation 189934. Both observed 204132 bindings and 1341 current
claims. Their sorted JSON claim digests matched
`8787c2f00356385c506b534f2aa4c2ab09b8cfb15aafdceab1356fe6454ac091`.
Each process retrieved 1000 individual claims and compared each with its
current record. Kernel read_bytes remained zero with the warm filesystem
cache. These are single observations, not cold-disk or MCP benchmarks.

| Stage | Baseline RSS KiB | Candidate RSS KiB | Baseline elapsed s | Candidate elapsed s |
|---|---:|---:|---:|---:|
| Open | 395172 | 88500 | 2.011 | 0.298 |
| Latest claims | 492168 | 173416 | 4.376 | 2.316 |
| 1000 selections | 492172 | 173432 | 4.530 | 2.468 |
| Close and drop handles | 417968 | 121592 | 4.561 | 2.542 |

Peak RSS fell from 499648 to 181228 KiB. After latest claims PSS fell
from 476840 to 162297 KiB and private dirty from 474320 to 161836 KiB.
The initial version 1d66570 opened a research-bytecode session even when
its call count stayed zero. An isolated first admission increased RSS from
23400 to 289748 KiB and a second reached 439436 KiB. The artifact occupied
76896363 bytes. Closing both left 291028 KiB resident. That residual alone
cannot distinguish allocator reuse from retained runtime state.

No canonical bytes changed. The reader still builds a full binding table
for enumeration. This result does not qualify a 64 MiB working set or the
aggregate cost of resident services.
