# E72 synthetic evaluation rights gate

`fixtures/synthetic_release.rights.json` is EIDOS-authored metadata for an
invented release. Its exact UTF-8 bytes have SHA-256
`7b9e17c62b42a52fa5931c6fdda7a4ef29016f5a94d9beee12f0d3871736e989`.
It binds the accepted E71/M3 v1 descriptor SHA-256
`c7aa26faa9e830505f1eaaa33e2cc484ce9790fe5f1af35eeb56be895edc35e9`,
which in turn binds the E69/M1 and E70/M2 metadata contracts. The terms grant
local synthetic evaluation operations only, with no redistribution. The named
verification role is CTO02; retention ends at 2027-12-31 00:00 UTC.

`authorize_current` rereads the local withdrawal marker directory on every
read, transform, reviewer access, regeneration, or publication request. A
missing registry denies access. `withdraw` creates a durable marker that makes
all later requests fail, including replay of a previously allowed manifest.
The fixture and tests never open evaluation source bytes. M4 must call the gate
before any source read and must keep the authoritative registry available to
every operation. This E72 gate does not approve any actual or public source;
its identity and rights remain pending and excluded.

## E73 synthetic transform example

`test_transform.py` defines the invented two-line UTF-8 source literal `SOURCE`.
Its SHA-256 is
`5bd82c122b817d490dc0907dae74e660ef81aab1f517f496c289a1e247e6a2bc`.
The two hand-authored candidate spans use E71's train/validation group IDs.
The exact v1 transformation output SHA-256 is
`05f66b862a0e8ea28568055458022eec1711f6083911d5c0b961e385b161f409`.
Offsets refer to Unicode code points in the original decoded text; exact text
hashes use original UTF-8 bytes, and a separate NFC hash records normalized
text under the pinned Unicode 16.0.0 rules. Results are candidates for later
M5 review, never approved HLM mappings.
The tested entry point calls E72's current rights gate twice before opening
source bytes, once for read and once for transform. Denied or withdrawn rights
leave the source unread and produce no transform output.
