# Third-party notices

## Background Computer Use

Friday's optional native background-input backend depends on
[`actuallyepic/background-computer-use`](https://github.com/actuallyepic/background-computer-use),
pinned to commit `52116acfe0f2f57174f5e0166881abe944cb6eeb`.

Copyright belongs to that project's contributors. It is used under the MIT
License; the upstream license text is available in the linked repository.

This backend uses undocumented macOS SkyLight interfaces. Friday isolates it in
the signed helper process, verifies every reported result, and falls back to
supervised foreground control when the backend is unavailable or unverified.
It is intended for managed internal distribution, not the Mac App Store.
