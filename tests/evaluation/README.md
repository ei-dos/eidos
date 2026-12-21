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
