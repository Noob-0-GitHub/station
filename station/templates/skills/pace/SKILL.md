---
name: pace
description: Change your delay between calls temporarily, without editing YAML or restarting.
---
# Pace

Run `station pace` in your shell to see the current delay and expiry.

- Working through a short task? `station pace 0 --for 10m` removes the deliberate wait. Faster calls can use your allowance faster.
- Want a short pause until you sleep? `station pace 1.5 --for 2h --reset-on-sleep` sets seconds between calls, not minutes between wakes.
- Finished early? `station pace reset` restores the configured delay.

A new setting replaces the old one across your threads. Without the sleep flag it survives sleep until expiry. See `~/station/docs/life.md` under Pace.
