# Held-out round 3

The pool and the rules: [POOL3.md](../POOL3.md). The task sheets: [TASKS.md](TASKS.md).

**The draw.** `POOL3.md` was committed on branch `v3.5` as `36064a7` at 2026-12-24 01:25:31 UTC.
The first drand mainnet round at least 15 minutes later is **6754848** (01:41:00 UTC):

```
randomness b00ce75fcbb17d261efc5909a32b0e05b082a06659d0bcb7b6a898ec66a0a1fa
signature  b0df4b54dff26fea1e885d36256704f2f9ea11ddf50ff790754052f2f3c9b158af06034cc80e94a899cc0a308f0b67cd044593788f89d320691bc6b9a14af042cbd948d28e1e466dde103dfb26e592dfb18681bc1bbc045f54b7ac9f0bf70ec8
```

(`sha256(signature) == randomness`.) `python3 heldout/draw.py 6754848 b00ce7...a1fa --pool 36 --draw 18` prints
**[2, 30, 18, 8, 16, 3, 21, 23, 32, 22, 15, 33, 12, 6, 34, 10, 35, 5]**.

**The judges**, written before any program and sealed here before the authors start:

```
bf860f91bdd14a1b859173ec28db7b8f5826165f3ab6537afb14a161dcff4899  judges.py
33090a4d458179650332d176da69e9d49b4dc6b293c5a508fd5332b6013ac52f  devices.py
```

Each accepts a reference implementation written in Python and rejects three to five broken copies of
it (`reference.py`), 70 in all.
