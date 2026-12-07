#!/usr/bin/env python3
# Fix duplicate block in grabber.py after line 274.
import sys

path = "strategies/grabber.py"
lines = open(path, encoding="utf-8").readlines()

keep = []
i = 0
while i < len(lines):
    ln = lines[i]
    # We want to keep the first target_choice block (lines up to the real return make_signal).
    # Detect the accidental concatenated line at 277.
    if i >= 276 and "target = asia_extreme        rungs" in ln:
        # skip to next clean block start (line 278 '    else:')
        i += 1
        continue
    if i >= 277 and ln.strip() == "else:" and i+1 < len(lines) and "rungs = [facts.previous_day.low" in lines[i+1]:
        # skip the entire duplicate block from here until we hit the real 'target_choice =' line.
        while i < len(lines) and "target_choice = str(settings.get" not in lines[i]:
            i += 1
        continue
    keep.append(ln)
    i += 1

open(path, "w", encoding="utf-8").writelines(keep)
print("wrote", len(keep), "lines")
