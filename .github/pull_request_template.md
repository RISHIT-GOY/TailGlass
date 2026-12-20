## Summary

Describe what changed and why.

## Checklist

- [ ] `python -m unittest discover -s tests -v` passes
- [ ] `python -m compileall app.py engine tests scripts assets` passes
- [ ] Engine safety invariants preserved (journal before truncate, CRC verify before commit, Zip Slip check)
- [ ] UI checked at `1060×700` across *Obsidian Tide*, *Glacier Prism*, and *Amber Dusk* (if `ui/` changed)
- [ ] No build artifacts (`dist/`, `build/`, `*.exe`, `.venv/`) staged
