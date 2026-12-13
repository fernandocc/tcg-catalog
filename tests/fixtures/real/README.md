Real camera frames for `tests/test_matching.py` (`RealFrames`). Optional: the test skips when this folder has no pictures.

Easiest: turn on **Save test frames** on the Scan & Sort page while scanning. Frames are labelled automatically at
Finish batch into `recordings/labeled/`, which the test also reads (see `scan_recorder.py`). Wrong adds and cards that
were never added land in `recordings/review/`: rename them as below and move them to `recordings/labeled/` to keep them.

By hand:

Record frames while scanning with `SCAN_RECORD=<folder>` (see `live_scanner.py`), pick ones with a card in the
Slinger, and copy them here named:

- `<card id with ':' as '_'>__<anything>.jpg`, e.g. `pokemon_me6-4__cacnea.jpg`: must be added as that card (any printing of it)
- `uncatalogued__<anything>.jpg`: a card that is NOT in the card data (e.g. a brand-new set): must not be added at all

Raw landscape frames are rotated like the scanner does.
